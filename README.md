# Host Analyzer

メインフレーム資源(COBOL・COPY句・JCL など)の静的解析ツール。開発中。

## 必要なもの

- Python 3.12 以上(外部ライブラリは不要)

## 使い方

このフォルダに移動してから実行する。

PowerShell:
```
$env:PYTHONPATH = "src"
python -m host_analyzer normalize <ファイルまたはフォルダ>
```

コマンドプロンプト:
```
set PYTHONPATH=src
python -m host_analyzer normalize <ファイルまたはフォルダ>
```

### normalize: COBOL ソースの正規化

COBOL ソース(PGM・COPY句)を固定形式の桁の領域に分け、継続行をつなぎ、問題のある行を警告として集計する。

```
python -m host_analyzer normalize <フォルダ> --ext .cbl --ext .cpy   # 拡張子で絞る
python -m host_analyzer normalize <フォルダ> --details               # 警告を1件ずつ表示
python -m host_analyzer normalize <フォルダ> --encoding cp932        # 文字コード(既定: cp932)
```

警告のメッセージには、ファイル名・行番号・桁と警告の種類だけが出る。ソースの中身は出ない。

| 警告 | 意味 |
|---|---|
| `COLUMN_SHIFT` | 漢字を含む行で、シフトコード(SO/SI)の除去による桁ずれがある |
| `COLUMN_SHIFT_POSSIBLE` | 漢字を含む行で、桁ずれの可能性がある(判定できない) |
| `DBCS_CROSSES_BOUNDARY` | 漢字が桁の区切り(72桁目など)をまたいでいる |
| `DECODE_ERROR`(エラー) | 指定した文字コードとして読めないバイトがある |
| `TAB_CHARACTER` | タブ文字がある(8桁間隔で空白に展開した) |
| `LINE_TOO_LONG` | 行が80桁を超えている |
| `UNKNOWN_INDICATOR` | 7桁目に想定外の文字がある |
| `ORPHAN_CONTINUATION` / `CONTINUATION_IN_AREA_A` / `CONTINUATION_WITHOUT_QUOTE` | 継続行の書き方が想定と違う |
