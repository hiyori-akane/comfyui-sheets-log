# saa-gws-record — 生成〜記録の自動化（shell / Python 比較版）

SAA CLI で画像を1枚生成し、その生成条件を Google スプレッドシートに1行追記します。
**同じ処理を shell と Python の2実装で書いてあります。** 記事の比較材料が主目的ですが、
どちらか片方だけ使っても普通に動きます。


| 実装 | ファイル |
|---|---|
| shell | [`generate_and_record.sh`](./generate_and_record.sh) |
| Python | [`generate_and_record.py`](./generate_and_record.py) |

ループも自己評価も入れていません（それは ②③ の担当）。ここは決定的な一本道だけです。

## 何を記録するか

Issue #38 の「残す項目」に沿って、1回の生成につき1行、次の15列を追記します。

| # | 列 | 例 |
|---|---|---|
| 1 | `generated_at` | `2026-08-09T00:32:20Z`（UTC） |
| 2 | `seed` | `12345` |
| 3 | `positive` | プロンプト全文 |
| 4 | `negative` | ネガティブ全文 |
| 5 | `model` | `waiIllustriousSDXL_v160.safetensors` |
| 6 | `sampler` | `euler_ancestral` |
| 7 | `scheduler` | `normal` |
| 8 | `cfg` | `7.0` |
| 9 | `steps` | `28` |
| 10 | `width` | `1024` |
| 11 | `height` | `1360` |
| 12 | `output_path` | `./output/20260809T003220Z-12345.png` |
| 13 | `drive_file_id` | `--upload` 時のみ |
| 14 | `drive_link` | `--upload` 時のみ |
| 15 | `tool` | `shell` / `python` |

最終行の `tool` は、両実装の結果が同じシートに混ざっても後から仕分けできるようにするためのものです。

見出し行は自動では作りません。最初に一度だけ、シートの1行目に上の列名を手で入れておくと読みやすくなります。

### シードの扱い（ここが要点）

`saa-agent.py` は **使用したシードを標準出力に出しません**。既定の `--seed -1` はランダムなので、
そのまま呼ぶと「生成はできたが、何のシードだったか分からない」＝記録として成立しません。

そこでこのスクリプトは、**呼び出す前に自分でシードを決めて、常に明示的な整数を `--seed` に渡します**。
`--seed` を省略した場合は OS の CSPRNG から 32bit 整数を作ります（shell は `/dev/urandom`、
Python は `secrets`）。これで「シートの seed 列をコピーして `--seed` に貼れば同じ画像が出る」が成立します。

## 前提

| 必要なもの | 用意のしかた | shell | Python |
|---|---|:-:|:-:|
| `saa-agent.py` | [SAA](https://github.com/mirabarukaso/character_select_stand_alone_app) 本体に同梱。バックエンドを起動しておく | ✅ | ✅ |
| `gws` | `brew install googleworkspace-cli` → `gws auth setup` → `gws auth login` | ✅ | ✅ |
| `python3` | 3.9 以上 | ✅ | ✅ |
| `jq` | `brew install jq` | ✅ | — |

`gws` の初期設定（GCP プロジェクト作成〜OAuth クライアント作成）は手数が多いので、
記事に実際の手順をまとめてあります。

## セットアップ

```sh
cp .env.example .env
# .env の SPREADSHEET_ID と SAA_AGENT を埋める
```

`SPREADSHEET_ID` はスプレッドシート URL の `/d/` と `/edit` の間の文字列です。

設定は **`.env` → 環境変数 → コマンドライン引数** の順に優先されます（右が勝ち）。

## 使い方

引数は両実装で完全に同じです。

```sh
# shell 版
./generate_and_record.sh --positive "1girl, pink hair, solo, masterpiece"

# Python 版
./generate_and_record.py --positive "1girl, pink hair, solo, masterpiece"
```

```sh
# 生成条件を細かく指定する
./generate_and_record.sh \
  --positive "1girl, pink hair, heart-shaped pupils, solo" \
  --negative "worst quality, bad hands" \
  --model "waiANIMA_v10.safetensors" \
  --sampler euler_ancestral \
  --cfg 5.5 \
  --steps 30 \
  --width 832 --height 1216

# シートの seed 列を貼って同じ画像をもう一度出す
./generate_and_record.sh --positive "..." --seed 12345

# 画像を Google ドライブにも上げて、リンクごと記録する
./generate_and_record.sh --positive "..." --upload --drive-folder <FOLDER_ID>

# 何も実行せず、実行予定のコマンドだけ見る
./generate_and_record.sh --positive "..." --dry-run
```

主なオプション（`--help` で全部出ます）:

| オプション | 既定値 | 説明 |
|---|---|---|
| `--positive` | （必須） | ポジティブプロンプト |
| `--negative` | 空 | ネガティブプロンプト |
| `--model` | `waiIllustriousSDXL_v160.safetensors` | チェックポイント名 |
| `--sampler` / `--scheduler` | `euler_ancestral` / `normal` | サンプラー・スケジューラ |
| `--cfg` / `--steps` | `7.0` / `28` | CFG・ステップ数 |
| `--width` / `--height` | `1024` / `1360` | 解像度 |
| `--seed` | 自動生成 | シード。省略時も必ず明示値が記録される |
| `--output` | `<OUTPUT_DIR>/<UTC時刻>-<seed>.png` | 出力 PNG のパス |
| `--spreadsheet` | `.env` の `SPREADSHEET_ID` | 追記先スプレッドシート ID |
| `--api-address` | saa-agent.py の既定値（`127.0.0.1:58188`） | ComfyUI/WebUI バックエンドのアドレス。SAA と ComfyUI が別ポートで動く環境では必須 |
| `--upload` / `--drive-folder` | 無効 | ドライブへのアップロード（任意） |
| `--dry-run` | 無効 | 実行せずコマンドを表示 |

## shell 版と Python 版の比較

同じ外部 CLI を同じ順序で叩くように書いたうえで、**実装して実際に差が出たところ**だけを挙げます。

| 観点 | shell | Python |
|---|---|---|
| 依存 | bash + **jq** + coreutils | python3 のみ（`pip install` 不要） |
| 行 JSON の組み立て | `jq -c -n --arg ...` が実質必須 | `json.dumps` が標準で入っている |
| 応答 JSON のパース | `jq -r '.id'` | `json.loads` |
| 引数パース | `while` + `case` を手書き。`--flag=value` の展開も自前 | `argparse` が型検証・`--help`・エラー表示まで面倒を見る |
| 引数の値の検証 | 正規表現で自分で書く | `type=` に検証関数を渡すだけ |
| 外部コマンドの呼び出し | 配列 + `"${cmd[@]}"`。展開の作法を常に意識する | `subprocess.run([...])` はシェルを経由しないので、クォート事故が原理的に起きない |
| 終了コードの意味付け | `case` 文 | `dict` ひとつ |
| 未定義変数・タイポ | `set -euo pipefail` で踏みとどまる（書かないと静かに壊れる） | 既定で `NameError` になる |
| 引数不足時の終了コード | 1（自前 `die`） | 2（argparse の慣習） |
| 行数 | 335 行 | 305 行（どちらもコメント・ヘルプ文込み） |
| 起動 | 速い | Python インタプリタの起動分だけ遅い（1枚生成なら誤差） |

実装していて一番効いたのは **プロンプトを JSON に載せるところ** でした。

- `gws sheets +append` の `--values` はカンマ区切りなので、`1girl, pink hair, solo` のような
  プロンプトはそのまま列がずれます。**`--json-values` 一択**です。
- その JSON をシェルで手書きしようとすると、`"`・`\`・改行のエスケープを自分でやることになり、
  ほぼ確実にどこかで壊れます。結局 `jq` を呼ぶのが正解で、つまり **shell 版は jq への依存から逃げられません**。
- Python 側は `json` が標準ライブラリなので、この問題自体が発生しません。

逆に言えば、**jq を1つ入れる前提を飲めるなら shell でも普通に書けます**。
「Python じゃないと無理」という差は、少なくともこの規模の決定的な処理では出ませんでした。

## テスト

SAA バックエンドにも Google にも繋がずに、**2つの実装が同じ外部コマンドを同じ順序で叩いているか**を検証できます。

```sh
./tests/run_parity_test.sh
```

`tests/stub/` の偽 `gws` と偽 `saa-agent.py` を `PATH` に差し込み、受け取った argv を記録して
shell 版と Python 版の結果を `diff` します。検証しているのは次の5点です。

1. 基本ケースの呼び出し列の一致（`--output` を省略し、既定の出力パス規則も含めて比較）
2. `--upload` ありのケースの呼び出し列の一致（アップロード → webViewLink 取得 → 追記の3コマンド）
3. `--dry-run` の出力の一致
4. `--dry-run` では外部コマンドを1つも呼ばないこと
5. 生成物が `--output` のパスに作られること

プロンプトにはカンマ・ダブルクォート・バックスラッシュ・改行・日本語を全部入れてあり、
`jq -c` と `json.dumps` が **同一のバイト列**を出すことをここで担保しています。

実行時刻と `tool` 列は実装間で違って当然なので、比較前に伏せ字にしています。

その他のチェック:

```sh
bash -n generate_and_record.sh
python3 -m py_compile generate_and_record.py
shellcheck generate_and_record.sh   # 入っていれば
```

## 実機での確認

上のテストはあくまでスタブなので、最後は本物で1回通してください。

1. SAA バックエンドを起動する
2. `gws auth login` 済みであることを確認する（`gws drive files list --params '{"pageSize": 1}'`）
3. `--dry-run` を付けて、実行されるコマンドが意図どおりか見る
4. `--dry-run` を外して1回実行し、シートに1行増えていることを確認する
5. その行の `seed` をコピーして `--seed` に渡し、同じ画像が出ることを確認する
