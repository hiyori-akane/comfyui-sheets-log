# 画像の生成条件をGoogleスプレッドシートに記録するスクリプト

画像を生成しながら、使った条件をスプレッドシートに1行ずつ残します。2つの版があり、使うほうだけで動きます。

| フォルダ | 内容 |
|---|---|
| saa-cli | SAA CLIを通して生成する版（shell版とPython版） |
| comfyui-api | ComfyUIのAPIを直接使う版 |

- 使い方は、それぞれのフォルダのREADME.mdにあります。
- しくみの説明: [ComfyUIのAPIを直接叩いて、画像の生成条件をGoogleスプレッドシートに自動で記録する](https://zenn.dev/hiyori_akane/articles/comfyui-api-google-sheets-log)

.env.example を .env にコピーして、自分のスプレッドシートのIDなどを入れてください。最初は --dry-run を付けて実行すると安全です。

## ライセンス

このリポジトリのスクリプトは MIT License（`LICENSE`）です。ComfyUI、Character Select SAA、gws CLI、モデルは含みません。それぞれのライセンスに従ってください。
