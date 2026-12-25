# ComfyUI 直叩き版：生成〜記録の自動化

ComfyUI の HTTP API を直接叩いて画像を1枚生成し、生成条件を Google スプレッドシートに1行記録します。
`--upload` を付ければ画像を Google ドライブへ上げ、**セルにサムネイルを埋め込みます**。

`../saa-gws-record/`（SAA CLI 経由版）の後継ですが、置き換えではなく別物です。作った理由は次の2つ。

### 1. LoRA を指定できる

SAA CLI 経由では **LoRA を効かせる方法が原理的に存在しませんでした**。

- `saa-agent.py` には lora オプションが無く、バックエンドへ送るペイロードにも lora フィールドが無い
- ComfyUI 自体も A1111 の `<lora:name:weight>` 記法を**パースしない**（[Comfy-Org/ComfyUI#794](https://github.com/Comfy-Org/ComfyUI/issues/794) は機能要望として立っており、公式の答えは「LoraLoader ノードを使え」）

つまりプロンプトに `<lora:...>` と書いても、タグが素のテキストとして CLIP に入るだけで**何も起きません**。
ここでは `LoraLoader` ノードをワークフローに直接繋ぐので、正しく効きます。

### 2. Hires fix が再現する

`saa-agent.py` は hires fix のシードを CLI から受け付けず、内部で毎回ランダムに決めます。
そのため SAA 経由では、同じ `--seed` を渡しても高解像度化後の絵が一致しませんでした。

このスクリプトは `--hifix-seed` を持ち、**省略時はメインのシードを流用します**。同じ引数なら毎回まったく同じ画像が出ます。

## 前提

- **ComfyUI が起動していること**（既定 `http://127.0.0.1:8188`）
  - ⚠️ 別マシンの ComfyUI を使う場合、**`.local` のホスト名は避けて IP を直接指定してください。**
    macOS の Python は mDNS を解決できないことがあり、`curl` は通るのに
    このスクリプトだけ「接続できませんでした」で落ちる、という嵌り方をします
    （その場合はエラーメッセージがヒントを出します）
- **`gws` が認証済みであること**（`gws auth login`）。GCLOUD CLI と GWS CLI のセットアップ手順は `../saa-gws-record/README.md` と対応する記事を参照してください
- Python 3.9 以降。**`pip install` は不要です**（標準ライブラリのみ）

## セットアップ

```sh
cp .env.example .env
# .env の SPREADSHEET_ID を埋める
```

`SPREADSHEET_ID` はスプレッドシート URL の `/d/` と `/edit` の間の文字列です。
空のままでも動きますが、その場合は生成だけして記録はスキップします。

追記先のタブは既定で `ComfyUI` です。**あらかじめその名前のタブを作っておいてください。**

## 使い方

```sh
# 最小構成
./generate_and_record_comfy.py --positive "1girl, pink hair, solo, masterpiece"

# LoRA を2つ重ねる（重みは model 側:clip 側）
./generate_and_record_comfy.py \
  --positive "1girl, solo" \
  --lora "myStyle.safetensors:0.8" \
  --lora "myChara.safetensors:0.6:0.4"

# 高解像度化する（1.5倍）
./generate_and_record_comfy.py --positive "..." --hifix --hifix-scale 1.5

# 画像もドライブへ上げ、サムネイルをセルに埋め込む
./generate_and_record_comfy.py --positive "..." --upload --drive-folder <FOLDER_ID>

# 何も実行せず、投げるワークフローとコマンドだけ見る
./generate_and_record_comfy.py --positive "..." --dry-run
```

### オプション

| オプション | 既定 | 説明 |
|---|---|---|
| `--positive` | （必須） | ポジティブプロンプト |
| `--negative` | 空 | ネガティブプロンプト |
| `--model` | `waiIllustriousSDXL_v160.safetensors` | チェックポイント名 |
| `--lora NAME[:MODEL_W[:CLIP_W]]` | なし | 適用する LoRA。**複数回指定可**。重み省略時は `1.0`、CLIP 側省略時は MODEL 側と同値 |
| `--sampler` | `euler_ancestral` | サンプラー |
| `--scheduler` | `normal` | スケジューラ |
| `--cfg` | `7.0` | CFG スケール |
| `--steps` | `28` | ステップ数 |
| `--width` / `--height` | `1024` / `1360` | 寸法。16 以上の 8 の倍数 |
| `--seed` | ランダム | シード |
| `--hifix` | 無効 | 高解像度化を有効にする |
| `--hifix-scale` | `2.0` | 元寸に対する倍率 |
| `--hifix-denoise` | `0.55` | 2パス目の denoise 強度 |
| `--hifix-steps` | `20` | 2パス目のステップ数 |
| `--hifix-model` | `RealESRGAN_x4plus_anime_6B.pth` | アップスケールモデル |
| `--hifix-seed` | `--seed` と同値 | 2パス目のシード |
| `--output` | `<OUTPUT_DIR>/<日時>-<seed>.png` | 保存先 |
| `--spreadsheet` | env | 追記先スプレッドシート ID |
| `--sheet-name` | `ComfyUI` | 追記先のタブ名 |
| `--upload` | 無効 | ドライブへアップロードする。**ファイルは「リンクを知る全員が閲覧可」になります** |
| `--drive-folder` | env | アップロード先フォルダ ID |
| `--comfy-url` | `http://127.0.0.1:8188` | ComfyUI のアドレス |
| `--timeout` | `600` | 生成完了を待つ秒数 |
| `--no-validate` | 無効 | `/object_info` によるモデル名の事前検証をしない |
| `--dry-run` | 無効 | 何も実行せず内容だけ表示 |

`--hifix-*` を1つでも指定すると `--hifix` は**自動で有効になります**。`--hifix-scale 1.5` とだけ書いて無言で無視される、という事故を防ぐためです。

## 記録される24列

| # | 列 | 備考 |
|---|---|---|
| 1 | `generated_at` | UTC の ISO8601 |
| 2 | `seed` | |
| 3 | `positive` | **打った文字列そのまま**（LoRA をタグ化しないので汚れません） |
| 4 | `negative` | |
| 5 | `model` | |
| 6 | `lora` | `名前:model側:clip側` を `, ` 区切りで正規化。そのまま `--lora` に貼り戻せます |
| 7 | `sampler` | |
| 8 | `scheduler` | |
| 9 | `cfg` | |
| 10 | `steps` | |
| 11 | `width` | |
| 12 | `height` | |
| 13 | `hifix` | `TRUE` / `FALSE` |
| 14 | `hifix_scale` | 無効時は空 |
| 15 | `hifix_denoise` | 無効時は空 |
| 16 | `hifix_steps` | 無効時は空 |
| 17 | `hifix_model` | 無効時は空 |
| 18 | `hifix_seed` | 無効時は空 |
| 19 | `output_path` | |
| 20 | `drive_file_id` | `--upload` 時のみ |
| 21 | `drive_link` | `webViewLink` |
| 22 | `thumbnail` | `=IMAGE(...)` |
| 23 | `prompt_id` | ComfyUI の実行 ID。`/history/<id>` で後から引けます |
| 24 | `tool` | `comfy` |

見出し行は自動で作りません。必要なら手で貼ってください。

hifix 無効時にパラメータ列を既定値ではなく**空**にしているのは、実際に2倍アップスケールしていない行に `2.0` と書くのは記録として嘘になるからです。

## ⚠️ LoRA はチェックポイントと噛み合わないと「無言で」効きません

LoRA 周りで一番たちが悪いのがこれです。**チェックポイントと LoRA のアーキテクチャが合っていないと、
ComfyUI はエラーを出さずに成功します。** ログに `lora key not loaded` が大量に出るだけで、
生成された画像は LoRA 無しのものと **1バイトも違いません**。

実際に SD1.5 系の LoRA を SDXL のチェックポイントに当てて確かめました。
`--lora` を付けた場合と付けなかった場合で、PNG のハッシュこそ違うものの
（ComfyUI がワークフローを PNG メタデータに埋めるため）、**画素は完全に一致**していました。

そこでこのスクリプトは、生成後に ComfyUI のログを覗いて拾い上げます。

```
警告: LoRA のキーが 292 個読み込まれませんでした。チェックポイントと LoRA の
アーキテクチャが合っていない可能性があります（この場合、生成結果は LoRA 無しと
まったく同じになります）
```

これが出たら、その LoRA はそのチェックポイントでは使えません。SDXL のモデルには SDXL 用の LoRA を使ってください。

なお ComfyUI が `/internal/logs/raw` を持たないバージョンでは、この検出は静かにスキップされます（生成自体には影響しません）。

## モデル名は生成前に検証されます

実行前に `/object_info` を引いて、`--model` / `--lora` / `--sampler` / `--scheduler` / `--hifix-model` が
バックエンドに実在するかを確認します。タイポは生成を待たずにその場で落ちます。

```
エラー: LoRA がバックエンドに見つかりません: myStyl.safetensors
  利用可能: myStyle.safetensors, myChara.safetensors, ...
```

急ぐときは `--no-validate` で飛ばせます。

## サムネイルの仕組み

Google スプレッドシートのセルに画像を入れる方法は、実は選択肢がほとんどありません。

- **Sheets REST API v4 には「セル内画像」を作る機能がありません。** `CellData` に画像用のフィールドが無く、Google ネイティブのセル内画像は Apps Script の `CellImageBuilder` 専用です
- したがって REST から入れられるのは **`=IMAGE()` 数式**だけです。これには `valueInputOption=USER_ENTERED` が必須で、`RAW` だとただの文字列になります
- **`=IMAGE()` は `drive.google.com` ホストの URL を公式に拒否します。** つまり `drive_link`（`webViewLink`）はそのまま使えません
- そこで `https://lh3.googleusercontent.com/d/<FILE_ID>` の形に組み替えて渡しています。この形式で読ませるにはファイルが公開されている必要があるため、`--upload` は**アップロード直後に「リンクを知る全員が閲覧可」を付与します**
- Drive API の `thumbnailLink` は約1日で失効するので、恒久的な記録には使えません
- `data:image/png;base64,...` も使えません（`=IMAGE()` は data URL 非対応。base64 が使えるのは Apps Script 側だけで、そちらもセル上限 50,000 文字 ≒ 画像1枚 37KB が限界です）

### 外部 URL の許可を自動で入れています

ここが最後の関門でした。上の条件をすべて満たしても、**API から入れた `=IMAGE()` は
そのままではセル上で `#REF!` になります。**

```
Please use a desktop web browser to allow access to fetch data from external urls.
```

Google スプレッドシートは、API 経由で作られた `IMAGE` / `IMPORT` 系の数式が外部 URL を
取りに行くことを既定で許可せず、ブラウザで開いて手で承認するまで保留します。
自動化の意味が薄れるので、このスクリプトは `--upload` 時に
`importFunctionsExternalUrlAccessAllowed` を立ててから追記します。

```
gws sheets spreadsheets batchUpdate --params '{"spreadsheetId":"..."}' --json '{
  "requests":[{"updateSpreadsheetProperties":{
    "properties":{"importFunctionsExternalUrlAccessAllowed":true},
    "fields":"importFunctionsExternalUrlAccessAllowed"}}]}'
```

呼び出しは冪等なので、毎回叩いても問題ありません。

⚠️ **これはシート単位の設定で、API からは元に戻せません**（公式ドキュメントに
"Read only when true. When false, you can set to true." とあります）。
有効にしたシートでは `IMAGE` に限らず `IMPORTDATA` などの関数も外部 URL を
承認なしで取得できるようになるため、**他人と共有するシートで有効にする場合は
数式を書き込める人を絞ってください。**

### ⚠️ `--upload` は画像を公開します

サムネイルを表示するための仕組み上、`--upload` を付けたファイルは
**URL を知っていれば誰でも閲覧できる状態**になります。見られて困る画像には使わないでください。

### 行の高さを広げてください

既定の行の高さ（21px）だと画像が潰れて見えません。
**行番号を全選択 → 右クリック →「行のサイズを変更」→ 150〜200px** にしておくと快適です。

サムネイルが出ないときの切り分け:

| 見え方 | 原因 |
|---|---|
| `=IMAGE(...)` という文字列のまま | `valueInputOption` が効いていない |
| `#REF!`（外部 URL のエラー） | `importFunctionsExternalUrlAccessAllowed` が立っていない。シートをブラウザで開いて許可するか、上の `batchUpdate` を手で流す |
| `#VALUE!` | URL が拒否されたか、ファイルが非公開 |
| 潰れて見えない | 行の高さが足りない |

## 既知の注意（USER_ENTERED）

`=IMAGE()` を数式として評価させるために `USER_ENTERED` で追記しているので、その副作用があります。

- `generated_at` は日付値として、`seed` / `cfg` / `steps` などは数値として解釈されます
- **`=` `+` `-` `@` で始まるプロンプトは数式として解釈され、`#NAME?` などになります**

先頭に `'` を付ければ回避できますが、そうすると記録した文字列そのものが変質し、
「`positive` 列を貼り戻せば再現する」という前提が壊れるので、あえてやっていません。

## テスト

ComfyUI にも Google にも繋がずに、経路全体を検証できます。

```sh
./tests/run_tests.sh
```

検証しているのは次の6点です。

1. ワークフローのグラフが意図どおりに組めているか（LoRA 0/1/2本 × hifix あり/なし のゴールデンテスト）
2. LoRA が数珠つなぎになり、最終段が `CLIPTextEncode` と `KSampler` の両方に繋がっているか（ここが切れていると LoRA が黙って効かなくなります）
3. hifix の2パス目のシードがメインのシードと一致するか
4. `gws` を正しい順序で呼び、`USER_ENTERED` で `=IMAGE()` を含む24列の行を追記しているか
5. 存在しないモデル名を生成前に弾けるか。ComfyUI には選択肢の表現が2形式（`[[...], {}]` と `["COMBO", {"options": [...]}]`）混在しているので、両方を読めることを確認しています
6. LoRA が適用されなかったことを検出して警告できるか。またログ API を持たない ComfyUI でも生成が巻き添えで落ちないか

`tests/stub/gws` が偽の `gws`、`tests/comfy_stub.py` が偽の ComfyUI です。
ワークフローを意図的に変えたときは `UPDATE_GOLDEN=1 ./tests/run_tests.sh` で期待値を作り直してください。

## 実機での確認手順

スタブはあくまでスタブなので、最後は実機で通します。

1. `curl -s localhost:8188/object_info/LoraLoader | python3 -m json.tool` でノードの入力キーを確認
2. `--dry-run` でワークフローを目視。`CheckpointLoaderSimple → LoraLoader → LoraLoader → CLIPTextEncode` と数珠つなぎになっているか
3. **同じ seed で `--lora` あり/なしを2回実行し、画像が変わることを確認**（LoRA が効いていることの確認）
   - このとき **PNG のハッシュで比べてはいけません。** ComfyUI はワークフローを PNG の
     メタデータに埋めるので、画素がまったく同じでもハッシュは変わります。
     `sips -s format tiff a.png --out a.tiff` のように変換してから比べてください
4. `--hifix --hifix-scale 1.5` で出力が `width*1.5 × height*1.5` になることを確認
5. **`--hifix --seed N` で2回実行し、完全に同一の画像が出ることを確認**（SAA 版では一致しません）
6. `--upload` 後に `gws drive permissions list --params '{"fileId":"<ID>"}'` で `type=anyone, role=reader` を確認
7. シートを開き、行の高さを広げてサムネイルが表示されることを確認
8. シートの `seed` / `positive` / `lora` を貼り戻して再実行し、同じ画像が出ることを確認
