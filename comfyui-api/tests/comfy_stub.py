#!/usr/bin/env python3
"""テスト用の偽 ComfyUI。

/object_info /prompt /history /view だけを、実物と同じ形の JSON で返す。
バックエンドも GPU も無しで通しの経路を検証するために使う。

投げられたワークフローは $COMFY_STUB_DUMP に保存されるので、
テスト側でグラフの中身を検証できる。
"""

import base64
import json
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

PROMPT_ID = "FAKE_PROMPT_ID"
SAVE_NODE_ID = "99"

# 1x1 の透明 PNG。/view の戻り値として使う。
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)

OBJECT_INFO = {
    "CheckpointLoaderSimple": {"ckpt_name": ["waiIllustriousSDXL_v160.safetensors", "other.safetensors"]},
    "LoraLoader": {"lora_name": ["styleA.safetensors", "charB.safetensors"]},
    "KSampler": {
        "sampler_name": ["euler", "euler_ancestral", "dpmpp_2m"],
        "scheduler": ["normal", "karras", "simple"],
    },
    "UpscaleModelLoader": {"model_name": ["RealESRGAN_x4plus_anime_6B.pth"]},
}

# ComfyUI には Combo 入力の表現が2つ混在している。
#   旧: [["選択肢A", "選択肢B"], {...}]
#   新: ["COMBO", {"options": [...]}]   ← io.Schema 系（0.28.0 の UpscaleModelLoader など）
# 両方を読めることを担保したいので、スタブ側でも実物どおりに使い分ける。
NEW_STYLE_SCHEMA = {"UpscaleModelLoader"}


def combo_spec(class_type: str, choices: list) -> list:
    if class_type in NEW_STYLE_SCHEMA:
        return ["COMBO", {"multiselect": False, "options": choices}]
    return [choices, {}]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # テスト出力を汚さない

    def _send_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)

        if parsed.path.startswith("/object_info/"):
            class_type = parsed.path[len("/object_info/"):]
            combos = OBJECT_INFO.get(class_type)
            if combos is None:
                self._send_json({})
                return
            required = {
                name: combo_spec(class_type, choices) for name, choices in combos.items()
            }
            self._send_json({class_type: {"input": {"required": required}}})
            return

        if parsed.path.startswith("/history/"):
            self._send_json({
                PROMPT_ID: {
                    "status": {"status_str": "success", "completed": True},
                    "outputs": {
                        SAVE_NODE_ID: {
                            "images": [{"filename": "stub.png", "subfolder": "", "type": "output"}]
                        }
                    },
                }
            })
            return

        # LoRA がチェックポイントに適用されなかったことを検出する経路のテスト用。
        # COMFY_STUB_LORA_UNLOADED=1 のときだけ「効かなかった」ログを返す。
        # このエンドポイントを持たない ComfyUI もあるので、既定では 404 を返して
        # 「無くても生成が巻き添えで落ちないこと」も同時に担保する。
        if parsed.path == "/internal/logs/raw":
            if os.environ.get("COMFY_STUB_LORA_UNLOADED") != "1":
                self._send_json({"error": "not found"}, status=404)
                return
            self._send_json({"entries": [
                {"t": "2999-01-01T00:00:00.000000", "m": "[WARNING] lora key not loaded: lora_unet_x.alpha\n"},
                {"t": "2999-01-01T00:00:00.000001", "m": "[WARNING] lora key not loaded: lora_unet_x.lora_up.weight\n"},
            ]})
            return

        if parsed.path == "/view":
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG_BYTES)))
            self.end_headers()
            self.wfile.write(PNG_BYTES)
            return

        self._send_json({"error": "not found"}, status=404)

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/prompt":
            self._send_json({"error": "not found"}, status=404)
            return

        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")

        dump_path = os.environ.get("COMFY_STUB_DUMP")
        if dump_path:
            with open(dump_path, "w", encoding="utf-8") as handle:
                json.dump(payload.get("prompt", {}), handle, ensure_ascii=False, indent=2)

        self._send_json({"prompt_id": PROMPT_ID})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8199
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
