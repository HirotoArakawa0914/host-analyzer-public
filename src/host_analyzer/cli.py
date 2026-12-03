"""コマンドライン入口。

    python -m host_analyzer normalize <ファイルまたはフォルダ>... [--details]

解析対象のソースに対して実行し、正規化の結果(警告の件数・種類)を確認するために使う。
"""

import argparse
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path

from host_analyzer.cobol.normalizer import DEFAULT_ENCODING, normalize_file
from host_analyzer.diagnostics import Severity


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
