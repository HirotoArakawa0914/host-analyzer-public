# Host Analyzer(1ファイル版)
# scripts/export_public.py が自動生成。元のコミット: 5cc6c0a
#
# 使い方: python host_analyzer.py normalize <ファイルまたはフォルダ>

# ======================================================================
# diagnostics.py
# ======================================================================
"""解析中に見つかった問題(警告など)の記録。

メッセージには位置と種類だけを書き、ソースの中身は含めない。
解析結果を共有するときに、ソースの中身が混ざらないようにするため。
"""

from dataclasses import dataclass
from enum import Enum


class Severity(Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: Severity
    message: str
    line: int | None = None
    column: int | None = None

# ======================================================================
# cobol/normalizer.py
# ======================================================================
"""1.1 ソース正規化: 固定形式の COBOL ソース(PGM・COPY句)を桁の領域に分け、継続行をつなぐ。

固定形式の桁(バイト単位):
    1-6 一連番号領域 / 7 標識領域 / 8-11 A領域 / 12-72 B領域 / 73-80 見出し領域

桁はバイト単位で数える。SJIS(cp932)の漢字は2バイト = 2桁で、EBCDIC の漢字と同じ幅になる。
ただし EBCDIC の漢字には前後にシフトコード(SO/SI)が1バイトずつ付く。SJIS への変換でこれが
除去されると、漢字より右側が詰まって桁がずれる。本モジュールは、このずれを補正せず、
検出して警告するだけにする(docs/adr/0002-column-shift-warn-only.md)。
"""

from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


DEFAULT_ENCODING = "cp932"

SEQUENCE_END = 6
INDICATOR_END = 7
AREA_A_END = 11
AREA_B_END = 72
RECORD_END = 80


class LineKind(Enum):
    CODE = "code"
    COMMENT = "comment"
    CONTINUATION = "continuation"
    DEBUG = "debug"
    BLANK = "blank"
    DIRECTIVE = "directive"  # 1桁目から始まる CBL / PROCESS 文


@dataclass(frozen=True)
class SourceLine:
    """物理行1行分。各領域の文字列は、行末の空白を削らずにそのまま持つ。"""

    number: int
    raw: str
    byte_length: int
    sequence: str
    indicator: str
    area_a: str
    area_b: str
    identification: str
    kind: LineKind
    dbcs_runs: int

    @property
    def content(self) -> str:
        """A領域 + B領域(8-72桁)。"""
        return self.area_a + self.area_b


@dataclass(frozen=True)
class LogicalLine:
    """継続行をつないだ後の1行。first_line〜last_line は元の物理行番号。"""

    text: str
    first_line: int
    last_line: int


@dataclass(frozen=True)
class NormalizedSource:
    name: str
    lines: tuple[SourceLine, ...]
    logical_lines: tuple[LogicalLine, ...]
    diagnostics: tuple[Diagnostic, ...]
    fixed_record_length: int | None


@dataclass
class _Collector:
    items: list[Diagnostic] = field(default_factory=list)

    def add(
        self,
        code: str,
        severity: Severity,
        message: str,
        line: int | None = None,
        column: int | None = None,
    ) -> None:
        self.items.append(Diagnostic(code, severity, message, line, column))


# ---------------------------------------------------------------------------
# 公開関数


def normalize_file(
    path: Path,
    *,
    encoding: str = DEFAULT_ENCODING,
    include_debug: bool = False,
    tab_size: int = 8,
) -> NormalizedSource:
    return normalize(
        path.read_bytes(),
        name=str(path),
        encoding=encoding,
        include_debug=include_debug,
        tab_size=tab_size,
    )


def normalize(
    data: bytes,
    *,
    name: str = "<memory>",
    encoding: str = DEFAULT_ENCODING,
    include_debug: bool = False,
    tab_size: int = 8,
) -> NormalizedSource:
    """ソースのバイト列を正規化する。

    include_debug: True なら 7桁目が D の行(デバッグ行)をコードとして扱う
                   (WITH DEBUGGING MODE 相当)。False ならコメント扱い。
    tab_size:      タブ文字を空白に展開するときの間隔。メインフレームのソースには
                   本来タブは無いため、見つけたら警告する。
    """
    diags = _Collector()
    texts = _decode_lines(data, encoding, tab_size, diags)
    lines = tuple(_split_line(i, t, encoding, diags) for i, t in enumerate(texts, start=1))
    fixed_length = _detect_fixed_record_length(lines)
    _check_column_shifts(lines, fixed_length, encoding, diags)
    logical = tuple(_join_continuations(lines, include_debug, diags))
    return NormalizedSource(
        name=name,
        lines=lines,
        logical_lines=logical,
        diagnostics=tuple(diags.items),
        fixed_record_length=fixed_length,
    )


# ---------------------------------------------------------------------------
# 読み込み


def _decode_lines(data: bytes, encoding: str, tab_size: int, diags: _Collector) -> list[str]:
    texts: list[str] = []
    # bytes.splitlines は \r\n / \n / \r だけで分割する
    for number, chunk in enumerate(data.splitlines(), start=1):
        try:
            text = chunk.decode(encoding)
        except UnicodeDecodeError as exc:
            text = chunk.decode(encoding, errors="replace")
            diags.add(
                "DECODE_ERROR",
                Severity.ERROR,
                f"{encoding} として読めないバイトがある(置換文字に置き換えた)",
                number,
                exc.start + 1,
            )
        if "\t" in text:
            text = text.expandtabs(tab_size)
            diags.add(
                "TAB_CHARACTER",
                Severity.WARNING,
                f"タブ文字がある({tab_size}桁間隔で空白に展開した)",
                number,
            )
        texts.append(text)
    return texts


def _width(ch: str, encoding: str) -> int:
    return len(ch.encode(encoding, errors="replace"))


# ---------------------------------------------------------------------------
# 桁の領域分け


def _split_line(number: int, text: str, encoding: str, diags: _Collector) -> SourceLine:
    cuts = (SEQUENCE_END, INDICATOR_END, AREA_A_END, AREA_B_END, RECORD_END)
    segments = ["" for _ in range(len(cuts) + 1)]
    column = 0  # 直前の文字までに使った桁数
    dbcs_runs = 0
    in_run = False
    for ch in text:
        width = _width(ch, encoding)
        start, end = column, column + width
        index = next((i for i, cut in enumerate(cuts) if start < cut), len(cuts))
        if index < len(cuts) and end > cuts[index]:
            diags.add(
                "DBCS_CROSSES_BOUNDARY",
                Severity.WARNING,
                f"2バイト文字が {cuts[index]} 桁目と {cuts[index] + 1} 桁目の境界をまたいでいる",
                number,
                start + 1,
            )
        segments[index] += ch
        column = end
        is_dbcs = width >= 2
        if is_dbcs and not in_run:
            dbcs_runs += 1
        in_run = is_dbcs

    if column > RECORD_END:
        diags.add(
            "LINE_TOO_LONG",
            Severity.WARNING,
            f"行が {RECORD_END} 桁を超えている({column} 桁)",
            number,
        )

    sequence, indicator, area_a, area_b, identification, _overflow = segments
    kind = _classify(number, text, indicator, area_a + area_b, diags)
    return SourceLine(
        number=number,
        raw=text,
        byte_length=column,
        sequence=sequence,
        indicator=indicator,
        area_a=area_a,
        area_b=area_b,
        identification=identification,
        kind=kind,
        dbcs_runs=dbcs_runs,
    )


def _classify(number: int, text: str, indicator: str, content: str, diags: _Collector) -> LineKind:
    head = text.lstrip().upper()
    if text[:1] not in ("", " ") and head.startswith(("CBL ", "PROCESS ")):
        return LineKind.DIRECTIVE
    if indicator in ("*", "/"):
        return LineKind.COMMENT
    if indicator == "-":
        return LineKind.CONTINUATION
    if indicator in ("D", "d"):
        return LineKind.DEBUG
    if indicator not in ("", " "):
        diags.add(
            "UNKNOWN_INDICATOR",
            Severity.WARNING,
            "7桁目(標識領域)に想定外の文字がある(コード行として扱った)",
            number,
            INDICATOR_END,
        )
    return LineKind.CODE if content.strip() else LineKind.BLANK


# ---------------------------------------------------------------------------
# 漢字を含む行の桁ずれ検出


def _detect_fixed_record_length(lines: tuple[SourceLine, ...]) -> int | None:
    """漢字を含まない行の長さがほぼそろっていれば、その長さを固定長とみなす。"""
    lengths = Counter(line.byte_length for line in lines if line.dbcs_runs == 0)
    total = sum(lengths.values())
    if total == 0:
        return None
    length, count = lengths.most_common(1)[0]
    if length >= AREA_B_END and count / total >= 0.9:
        return length
    return None


def _check_column_shifts(
    lines: tuple[SourceLine, ...], fixed_length: int | None, encoding: str, diags: _Collector
) -> None:
    """SO/SI が除去されて桁がずれている行を、ファイル単位で検出する。

    SO/SI は漢字の連なりの前後に必ず付くため、変換で除去されていれば、そのファイルの
    漢字を含む行はすべてずれている。そこで、除去の証拠がファイル内に1行でもあれば、
    漢字を含む行をすべて「ずれあり」(COLUMN_SHIFT)とする。証拠は次のどちらか。
      1. 固定長のファイルで、行の長さが「固定長 - 2 x 漢字の連なりの数」になっている。
      2. 漢字の連なりの直前・直後に、空白以外の1バイト文字が隣接している。
         SO/SI が空白に置き換わっていれば、漢字の前後には必ず空白が入るため。
    証拠がなければ「ずれの可能性あり」(COLUMN_SHIFT_POSSIBLE)とする。

    行の長さが固定長と同じでも、ずれていないとは言えない。除去で短くなった分を、
    行末の空白で埋めて固定長にそろえる変換があるため。
    """
    dbcs_lines = [line for line in lines if line.dbcs_runs > 0]
    evidence: dict[int, str] = {}
    for line in dbcs_lines:
        if fixed_length is not None and fixed_length - line.byte_length == 2 * line.dbcs_runs:
            evidence[line.number] = "行の長さが固定長より短い"
        elif _dbcs_touches_sbcs(line.raw, encoding):
            evidence[line.number] = "漢字の前後に空白がない"

    for line in dbcs_lines:
        shift = 2 * line.dbcs_runs
        first_col = _first_dbcs_column(line.raw, encoding)
        if evidence:
            reason = evidence.get(line.number, "同じファイルの他の行で SO/SI の除去を確認")
            _warn_shift(line, shift, first_col, reason, diags)
        else:
            diags.add(
                "COLUMN_SHIFT_POSSIBLE",
                Severity.WARNING,
                f"漢字を含む行。SO/SI 除去による桁ずれの可能性がある"
                f"(ずれる場合は最大 {shift} バイト)",
                line.number,
                first_col,
            )


def _warn_shift(line: SourceLine, shift: int, first_col: int, reason: str, d: _Collector) -> None:
    d.add(
        "COLUMN_SHIFT",
        Severity.WARNING,
        f"SO/SI 除去による桁ずれ: {first_col} 桁目以降が"
        f"最大 {shift} バイト左にずれている({reason})",
        line.number,
        first_col,
    )


def _first_dbcs_column(text: str, encoding: str) -> int:
    column = 0
    for ch in text:
        width = _width(ch, encoding)
        if width >= 2:
            return column + 1
        column += width
    return 0


def _dbcs_touches_sbcs(text: str, encoding: str) -> bool:
    widths = [_width(ch, encoding) for ch in text]
    for i, width in enumerate(widths):
        if width < 2:
            continue
        for j in (i - 1, i + 1):
            if 0 <= j < len(text) and widths[j] < 2 and text[j] != " ":
                return True
    return False


# ---------------------------------------------------------------------------
# 継続行の連結


def _join_continuations(
    lines: tuple[SourceLine, ...], include_debug: bool, diags: _Collector
) -> list[LogicalLine]:
    """継続行(7桁目が '-')を直前のコード行につなぐ。

    - 直前の行で英数字定数(引用符)が閉じていなければ、直前の行は 72桁目までを
      (行末の空白も含めて)定数の一部とし、継続行の最初の引用符の次から続ける。
    - そうでなければ、継続行の最初の空白以外の文字を、直前の行の最後の空白以外の
      文字の直後につなぐ。
    - 間にあるコメント行・空行は読み飛ばす。
    """
    result: list[LogicalLine] = []
    current: LogicalLine | None = None

    for line in lines:
        kind = line.kind
        if kind is LineKind.DEBUG:
            kind = LineKind.CODE if include_debug else LineKind.COMMENT
        if kind in (LineKind.COMMENT, LineKind.BLANK, LineKind.DIRECTIVE):
            continue

        content = _strip_inline_comment(line.content)
        if kind is LineKind.CODE:
            if current is not None:
                result.append(current)
            current = LogicalLine(content, line.number, line.number)
            continue

        # 継続行
        if current is None:
            diags.add(
                "ORPHAN_CONTINUATION",
                Severity.WARNING,
                "継続行の前にコード行がない(単独の行として扱った)",
                line.number,
            )
            current = LogicalLine(content, line.number, line.number)
            continue
        if line.area_a.strip():
            diags.add(
                "CONTINUATION_IN_AREA_A",
                Severity.WARNING,
                "継続行の A領域(8-11桁)が空白でない",
                line.number,
                INDICATOR_END + 1,
            )
        current = LogicalLine(
            _join(current.text, content, line.number, diags),
            current.first_line,
            line.number,
        )

    if current is not None:
        result.append(current)
    return result


def _join(previous: str, continuation: str, number: int, diags: _Collector) -> str:
    body = continuation.lstrip()
    delimiter = _open_literal_delimiter(previous)
    if delimiter is None:
        return previous.rstrip() + body
    # 定数の途中: 直前の行は 72桁目まで(削られた行末の空白を補う)
    padded = previous.ljust(AREA_B_END - INDICATOR_END)
    if body[:1] != delimiter:
        diags.add(
            "CONTINUATION_WITHOUT_QUOTE",
            Severity.WARNING,
            "定数の継続行が引用符で始まっていない",
            number,
        )
        return padded + body
    return padded + body[1:]


def _open_literal_delimiter(text: str) -> str | None:
    """行末で閉じていない英数字定数があれば、その引用符を返す。"""
    delimiter: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if delimiter is None:
            if ch in ("'", '"'):
                delimiter = ch
        elif ch == delimiter:
            if text[i + 1 : i + 2] == delimiter:
                i += 1  # 引用符を2つ重ねたエスケープ
            else:
                delimiter = None
        i += 1
    return delimiter


def _strip_inline_comment(text: str) -> str:
    """定数の外にある '*>'(行内コメント)以降を取り除く。"""
    delimiter: str | None = None
    for i, ch in enumerate(text):
        if delimiter is None:
            if ch in ("'", '"'):
                delimiter = ch
            elif text.startswith("*>", i):
                return text[:i]
        elif ch == delimiter:
            delimiter = None
    return text

# ======================================================================
# cli.py
# ======================================================================
"""コマンドライン入口。

    python -m host_analyzer normalize <ファイルまたはフォルダ>... [--details]

解析対象のソースに対して実行し、正規化の結果(警告の件数・種類)を確認するために使う。
"""

import argparse
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path



def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="host_analyzer")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("normalize", help="COBOL ソース(PGM・COPY句)の正規化を試し、警告を集計する")
    p.add_argument(
        "paths", nargs="+", type=Path, help="ファイルまたはフォルダ(フォルダは再帰的に探す)"
    )
    p.add_argument("--encoding", default=DEFAULT_ENCODING, help="文字コード(既定: cp932)")
    p.add_argument(
        "--ext",
        action="append",
        default=None,
        help="対象にする拡張子(例: --ext .cbl --ext .cpy)。省略時はすべてのファイル",
    )
    p.add_argument("--include-debug", action="store_true", help="7桁目が D の行をコードとして扱う")
    p.add_argument("--details", action="store_true", help="警告を1件ずつ表示する")

    args = parser.parse_args(argv)
    if args.command == "normalize":
        return _normalize(args)
    return 2


def _iter_files(paths: Sequence[Path], exts: Sequence[str] | None) -> Iterator[Path]:
    wanted = {e.lower() for e in exts} if exts else None
    for path in paths:
        candidates = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
        for file in candidates:
            if wanted is None or file.suffix.lower() in wanted:
                yield file


def _normalize(args: argparse.Namespace) -> int:
    by_code: Counter[str] = Counter()
    by_severity: Counter[Severity] = Counter()
    files_with_errors: list[str] = []
    file_count = line_count = logical_count = 0

    for file in _iter_files(args.paths, args.ext):
        result = normalize_file(file, encoding=args.encoding, include_debug=args.include_debug)
        file_count += 1
        line_count += len(result.lines)
        logical_count += len(result.logical_lines)
        for d in result.diagnostics:
            by_code[d.code] += 1
            by_severity[d.severity] += 1
            if args.details:
                location = f"{file}:{d.line or '-'}:{d.column or '-'}"
                print(f"{location}: {d.severity.value}: {d.code}: {d.message}")
        if any(d.severity is Severity.ERROR for d in result.diagnostics):
            files_with_errors.append(str(file))

    if file_count == 0:
        print("対象ファイルが見つからない", file=sys.stderr)
        return 1

    print("== 正規化の結果 ==")
    print(f"ファイル数: {file_count}")
    print(f"物理行数:   {line_count}")
    print(f"論理行数:   {logical_count}(継続行をつないだ後)")
    print("警告など:   " + ", ".join(f"{s.value}={by_severity[s]}" for s in Severity))
    for code, count in by_code.most_common():
        print(f"  {code}: {count}")
    if files_with_errors:
        print(f"エラーのあるファイル: {len(files_with_errors)}")
        for name in files_with_errors:
            print(f"  {name}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
