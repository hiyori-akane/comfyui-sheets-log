#!/usr/bin/env python3
"""ComfyUI を直接叩いて画像を1枚生成し、生成条件をスプレッドシートに1行記録する。

SAA CLI 版（../saa-gws-record/）との違いは次の2点に集約される。

1. LoRA を指定できる。
   saa-agent.py には lora オプションが無く、送信ペイロードにも lora フィールドが無い。
   ComfyUI 自体も A1111 の <lora:name:weight> 記法をパースしないため、SAA 経由では
   LoRA を効かせる方法が原理的に存在しなかった。ここでは LoraLoader ノードを
   ワークフローに直接繋ぐ。

2. Hires fix のシードを制御できる。
   saa-agent.py は hifix のシードを CLI から受け付けず、内部で毎回ランダムに決める。
   ここでは --hifix-seed を持ち、省略時はメインのシードを流用するので完全に再現する。

依存は標準ライブラリのみ。Google 側の操作は gws CLI に委ねている
（gws auth login 済みであることが前提）。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
import typing
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
TOOL_NAME = "comfy"

# 既定値。saa-agent.py の既定に合わせてある（乗り換えても同じ絵が出るように）。
DEFAULT_MODEL = "waiIllustriousSDXL_v160.safetensors"
DEFAULT_SAMPLER = "euler_ancestral"
DEFAULT_SCHEDULER = "normal"
DEFAULT_CFG = 7.0
DEFAULT_STEPS = 28
DEFAULT_WIDTH = 1024
DEFAULT_HEIGHT = 1360
DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
DEFAULT_TIMEOUT = 600
DEFAULT_SHEET_NAME = "ComfyUI"

DEFAULT_HIFIX_SCALE = 2.0
DEFAULT_HIFIX_DENOISE = 0.55
DEFAULT_HIFIX_STEPS = 20
DEFAULT_HIFIX_MODEL = "RealESRGAN_x4plus_anime_6B.pth"

# =IMAGE() は drive.google.com ホストの URL を受け付けない（Google 公式の制限）。
# webViewLink はそのまま使えないので、この形に組み替える。
THUMBNAIL_URL_TEMPLATE = "https://lh3.googleusercontent.com/d/{file_id}"

# 記録する列。README の表と必ず揃えること。
COLUMNS = [
    "generated_at", "seed", "positive", "negative", "model", "lora",
    "sampler", "scheduler", "cfg", "steps", "width", "height",
    "hifix", "hifix_scale", "hifix_denoise", "hifix_steps", "hifix_model", "hifix_seed",
    "output_path", "drive_file_id", "drive_link", "thumbnail", "prompt_id", "tool",
]

# --lora の書式: NAME[:MODEL_WEIGHT[:CLIP_WEIGHT]]
# 重みは省略可。名前に : を含む LoRA は扱えないが、実在しないので割り切る。
_FLOAT_RE = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
LORA_SPEC_RE = re.compile(rf"^([^:]+?)(?::({_FLOAT_RE}))?(?::({_FLOAT_RE}))?$")


def die(message: str) -> typing.NoReturn:
    print(f"エラー: {message}", file=sys.stderr)
    sys.exit(1)


def warn(message: str) -> None:
    print(f"警告: {message}", file=sys.stderr)


def load_dotenv(path: Path) -> None:
    """.env を読む。既に環境変数がある場合は上書きしない（右にあるものが勝つ）。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if not key.isidentifier():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


# --------------------------------------------------------------------------
# 引数
# --------------------------------------------------------------------------

def positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"整数を指定してください: {text}")
    if value <= 0:
        raise argparse.ArgumentTypeError(f"正の整数を指定してください: {text}")
    return value


def dimension(text: str) -> int:
    """EmptyLatentImage は 16 以上・8 の倍数しか受け付けない。"""
    value = positive_int(text)
    if value < 16 or value % 8 != 0:
        raise argparse.ArgumentTypeError(f"16 以上の 8 の倍数を指定してください: {text}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        # --hifix と --hifix-scale が接頭辞を共有するので、略記を無効にする。
        allow_abbrev=False,
        description="ComfyUI で画像を1枚生成し、生成条件をスプレッドシートに記録する",
    )

    gen = parser.add_argument_group("生成パラメータ")
    gen.add_argument("--positive", required=True, help="ポジティブプロンプト")
    gen.add_argument("--negative", default="", help="ネガティブプロンプト (既定: 空)")
    gen.add_argument("--model", default=DEFAULT_MODEL, help="チェックポイント名 (既定: %(default)s)")
    gen.add_argument(
        "--lora", action="append", metavar="NAME[:MODEL_W[:CLIP_W]]",
        help="適用する LoRA。複数回指定可。重み省略時は 1.0、CLIP 側省略時は MODEL 側と同値",
    )
    gen.add_argument("--sampler", default=DEFAULT_SAMPLER, help="サンプラー (既定: %(default)s)")
    gen.add_argument("--scheduler", default=DEFAULT_SCHEDULER, help="スケジューラ (既定: %(default)s)")
    gen.add_argument("--cfg", type=float, default=DEFAULT_CFG, help="CFG スケール (既定: %(default)s)")
    gen.add_argument("--steps", type=positive_int, default=DEFAULT_STEPS, help="ステップ数 (既定: %(default)s)")
    gen.add_argument("--width", type=dimension, default=DEFAULT_WIDTH, help="幅 (既定: %(default)s)")
    gen.add_argument("--height", type=dimension, default=DEFAULT_HEIGHT, help="高さ (既定: %(default)s)")
    gen.add_argument("--seed", type=int, default=None, help="シード (既定: 毎回ランダム)")

    hifix = parser.add_argument_group(
        "Hires fix",
        "--hifix-* を1つでも指定すると --hifix は自動で有効になる",
    )
    hifix.add_argument("--hifix", action="store_true", default=False, help="高解像度化を有効にする")
    hifix.add_argument("--hifix-scale", type=float, default=None,
                       help=f"元寸に対する倍率 (既定: {DEFAULT_HIFIX_SCALE})")
    hifix.add_argument("--hifix-denoise", type=float, default=None,
                       help=f"2パス目の denoise 強度 (既定: {DEFAULT_HIFIX_DENOISE})")
    hifix.add_argument("--hifix-steps", type=positive_int, default=None,
                       help=f"2パス目のステップ数 (既定: {DEFAULT_HIFIX_STEPS})")
    hifix.add_argument("--hifix-model", default=None,
                       help=f"アップスケールモデル (既定: {DEFAULT_HIFIX_MODEL})")
    hifix.add_argument("--hifix-seed", type=int, default=None,
                       help="2パス目のシード (既定: --seed と同じ値を使うので完全に再現する)")

    out = parser.add_argument_group("出力と記録")
    out.add_argument("--output", default=None, help="保存先パス (既定: <OUTPUT_DIR>/<日時>-<seed>.png)")
    out.add_argument("--spreadsheet", default=None, help="追記先スプレッドシート ID")
    out.add_argument("--sheet-name", default=None, help=f"追記先のタブ名 (既定: {DEFAULT_SHEET_NAME})")
    out.add_argument("--upload", action="store_true",
                     help="Google ドライブへアップロードし、サムネイルをセルに埋め込む"
                          "（ファイルは「リンクを知る全員が閲覧可」になります）")
    out.add_argument("--drive-folder", default=None, help="アップロード先フォルダ ID")

    misc = parser.add_argument_group("その他")
    misc.add_argument("--comfy-url", default=None, help=f"ComfyUI のアドレス (既定: {DEFAULT_COMFY_URL})")
    misc.add_argument("--timeout", type=positive_int, default=None,
                      help=f"生成完了を待つ秒数 (既定: {DEFAULT_TIMEOUT})")
    misc.add_argument("--no-validate", action="store_true",
                      help="/object_info によるモデル名の事前検証をしない")
    misc.add_argument("--dry-run", action="store_true", help="何も実行せず、投げる内容だけ表示する")

    return parser


def parse_lora_specs(specs: list[str] | None) -> list[tuple[str, float, float]]:
    """--lora の値を (名前, model 側の重み, clip 側の重み) に分解する。"""
    result = []
    for spec in specs or []:
        matched = LORA_SPEC_RE.match(spec)
        if not matched:
            die(f"--lora の書式が不正です: {spec} (NAME[:MODEL_W[:CLIP_W]])")
        name, model_weight, clip_weight = matched.groups()
        strength_model = float(model_weight) if model_weight is not None else 1.0
        # CLIP 側を省略したら model 側と同じ強さにする（A1111 の感覚に近づける）。
        strength_clip = float(clip_weight) if clip_weight is not None else strength_model
        result.append((name, strength_model, strength_clip))
    return result


def format_lora_column(loras: list[tuple[str, float, float]]) -> str:
    """記録用に正規化した文字列にする。そのまま --lora へ貼り戻せる形。"""
    return ", ".join(f"{name}:{sm}:{sc}" for name, sm, sc in loras)


# --------------------------------------------------------------------------
# ワークフロー構築
# --------------------------------------------------------------------------

class WorkflowBuilder:
    """API フォーマットのワークフローを組み立てる。

    静的な JSON テンプレートを持たないのは、LoRA の本数で
    ノード数が変わり、hires fix の有無でグラフの形が変わるため。
    """

    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self._next_id = 1

    def add(self, class_type: str, inputs: dict) -> str:
        node_id = str(self._next_id)
        self._next_id += 1
        self.nodes[node_id] = {"class_type": class_type, "inputs": inputs}
        return node_id


def build_workflow(args: argparse.Namespace, seed: int, loras: list[tuple[str, float, float]],
                   hifix: bool, hifix_scale: float, hifix_denoise: float,
                   hifix_steps: int, hifix_model: str, hifix_seed: int,
                   filename_prefix: str) -> dict:
    wf = WorkflowBuilder()

    ckpt = wf.add("CheckpointLoaderSimple", {"ckpt_name": args.model})
    model_ref: list = [ckpt, 0]
    clip_ref: list = [ckpt, 1]
    vae_ref: list = [ckpt, 2]

    # LoRA は数珠つなぎにする。LoraLoader が MODEL と CLIP の両方を
    # 受けて両方返すので、前段の出力をそのまま次段に渡すだけでよい。
    for name, strength_model, strength_clip in loras:
        node = wf.add("LoraLoader", {
            "model": model_ref,
            "clip": clip_ref,
            "lora_name": name,
            "strength_model": strength_model,
            "strength_clip": strength_clip,
        })
        model_ref = [node, 0]
        clip_ref = [node, 1]

    positive = wf.add("CLIPTextEncode", {"clip": clip_ref, "text": args.positive})
    negative = wf.add("CLIPTextEncode", {"clip": clip_ref, "text": args.negative})
    latent = wf.add("EmptyLatentImage", {
        "width": args.width, "height": args.height, "batch_size": 1,
    })

    sampler = wf.add("KSampler", {
        "model": model_ref,
        "seed": seed,
        "steps": args.steps,
        "cfg": args.cfg,
        "sampler_name": args.sampler,
        "scheduler": args.scheduler,
        "positive": [positive, 0],
        "negative": [negative, 0],
        "latent_image": [latent, 0],
        "denoise": 1.0,
    })
    image_ref = [wf.add("VAEDecode", {"samples": [sampler, 0], "vae": vae_ref}), 0]

    if hifix:
        # アップスケールモデルは倍率が固定（RealESRGAN なら4倍）なので、
        # 目的の寸法に合わせるために ImageScale を挟む。
        upscaler = wf.add("UpscaleModelLoader", {"model_name": hifix_model})
        upscaled = wf.add("ImageUpscaleWithModel", {
            "upscale_model": [upscaler, 0], "image": image_ref,
        })
        scaled = wf.add("ImageScale", {
            "image": [upscaled, 0],
            "upscale_method": "lanczos",
            "width": round(args.width * hifix_scale),
            "height": round(args.height * hifix_scale),
            "crop": "disabled",
        })
        encoded = wf.add("VAEEncode", {"pixels": [scaled, 0], "vae": vae_ref})
        sampler2 = wf.add("KSampler", {
            "model": model_ref,
            "seed": hifix_seed,
            "steps": hifix_steps,
            "cfg": args.cfg,
            "sampler_name": args.sampler,
            "scheduler": args.scheduler,
            "positive": [positive, 0],
            "negative": [negative, 0],
            "latent_image": [encoded, 0],
            "denoise": hifix_denoise,
        })
        image_ref = [wf.add("VAEDecode", {"samples": [sampler2, 0], "vae": vae_ref}), 0]

    wf.add("SaveImage", {"images": image_ref, "filename_prefix": filename_prefix})
    return wf.nodes


# --------------------------------------------------------------------------
# ComfyUI との通信
# --------------------------------------------------------------------------

def connection_error(base_url: str, exc: Exception, where: str) -> typing.NoReturn:
    message = f"ComfyUI に接続できませんでした ({where}): {exc}"
    host = urllib.parse.urlparse(base_url).hostname or ""
    if host.endswith(".local"):
        # curl は通るのに Python だけ落ちる、という嵌り方をしやすいので先回りする。
        message += (
            f"\n  ヒント: Python は .local (mDNS) を解決できないことがあります。"
            f"\n  `dscacheutil -q host -a name {host}` や"
            f" `curl -o /dev/null -w '%{{remote_ip}}' {base_url}` で IP を調べ、"
            f"\n  --comfy-url に IP を直接指定してください。"
        )
    die(message)


def comfy_get(base_url: str, path: str, params: dict | None = None) -> bytes:
    url = f"{base_url.rstrip('/')}{path}"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.read()
    except urllib.error.URLError as exc:
        connection_error(base_url, exc, url)


def comfy_get_json(base_url: str, path: str, params: dict | None = None) -> dict:
    payload = comfy_get(base_url, path, params)
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        die(f"ComfyUI の応答を JSON として解釈できませんでした ({path}): {exc}")


def queue_prompt(base_url: str, workflow: dict, client_id: str) -> str:
    body = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/prompt", data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        # ComfyUI は検証エラーを 400 + node_errors で返す。
        # ここを潰して出すと原因がまったく分からなくなるので、そのまま見せる。
        detail = exc.read().decode("utf-8", "replace")
        die(f"ComfyUI がワークフローを受け付けませんでした (HTTP {exc.code}):\n{detail}")
    except urllib.error.URLError as exc:
        connection_error(base_url, exc, f"{base_url.rstrip('/')}/prompt")

    prompt_id = result.get("prompt_id")
    if not prompt_id:
        die(f"prompt_id を取得できませんでした: {result}")
    return prompt_id


def wait_for_image(base_url: str, prompt_id: str, timeout: int) -> dict:
    """/history をポーリングして、出力された画像の情報を返す。

    進捗の細かい表示には WebSocket が要るが、websocket-client という
    外部依存を足したくないのでポーリングで済ませている。
    """
    started = time.monotonic()
    while True:
        history = comfy_get_json(base_url, f"/history/{prompt_id}")
        entry = history.get(prompt_id)
        if entry:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                die(f"ComfyUI の実行が失敗しました: {json.dumps(status, ensure_ascii=False)}")
            for node_output in entry.get("outputs", {}).values():
                images = node_output.get("images") or []
                if images:
                    return images[0]
            if status.get("completed"):
                die("実行は完了しましたが、画像が出力されませんでした")

        elapsed = time.monotonic() - started
        if elapsed > timeout:
            die(f"{timeout} 秒以内に生成が完了しませんでした (prompt_id={prompt_id})")
        print(f"\r生成中... {int(elapsed)}s", end="", file=sys.stderr, flush=True)
        time.sleep(1.0)


def warn_unloaded_lora_keys(base_url: str, since: str) -> None:
    """LoRA がチェックポイントに適用されなかった場合に警告する。

    チェックポイントと LoRA のアーキテクチャが噛み合わないと、ComfyUI は
    「lora key not loaded」を大量に出したうえで**何事もなかったように成功する**。
    生成物は LoRA 無しのものと1バイト違わないのに、エラーはどこにも出ない。
    これを黙って通すと「指定したのに効かない」で延々ハマるので、
    ComfyUI 側のログを覗いて拾い上げる。
    """
    # comfy_get は失敗すると die() するので、ここでは使わない。
    # ログ API は ComfyUI のバージョンによっては無く、あくまで「あれば嬉しい」情報なので、
    # 取れなくても生成そのものを巻き添えにしてはいけない。
    try:
        url = f"{base_url.rstrip('/')}/internal/logs/raw"
        with urllib.request.urlopen(url, timeout=10) as response:
            entries = json.loads(response.read()).get("entries", [])
    except Exception:
        return

    unloaded = sum(
        1 for entry in entries
        if entry.get("t", "") >= since and "lora key not loaded" in entry.get("m", "")
    )
    if unloaded:
        warn(f"LoRA のキーが {unloaded} 個読み込まれませんでした。"
             "チェックポイントと LoRA のアーキテクチャが合っていない可能性があります"
             "（この場合、生成結果は LoRA 無しとまったく同じになります）")


def download_image(base_url: str, image_info: dict, destination: Path) -> None:
    payload = comfy_get(base_url, "/view", {
        "filename": image_info.get("filename", ""),
        "subfolder": image_info.get("subfolder", ""),
        "type": image_info.get("type", "output"),
    })
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(payload)


def combo_options(spec) -> list[str] | None:
    """/object_info の入力定義から選択肢の一覧を取り出す。

    ComfyUI には2つの形式が混在している。選択肢でない入力なら None を返す。
      旧: [["選択肢A", "選択肢B"], {...}]
      新: ["COMBO", {"options": ["選択肢A", "選択肢B"], ...}]   ← io.Schema 系のノード
    """
    if not isinstance(spec, list) or not spec:
        return None
    head = spec[0]
    if isinstance(head, list):
        return head
    if head == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
        options = spec[1].get("options")
        return options if isinstance(options, list) else None
    return None


def validate_choices(base_url: str, class_type: str, input_name: str,
                     wanted: list[str], label: str) -> None:
    """/object_info でバックエンドに実在する名前かを確認する。

    タイポを生成前に弾ける。SAA 経由では見えなかった情報。
    """
    if not wanted:
        return
    info = comfy_get_json(base_url, f"/object_info/{class_type}")
    node = info.get(class_type)
    if not node:
        warn(f"{class_type} が見つからないため {label} の検証をスキップします")
        return
    spec = node.get("input", {}).get("required", {}).get(input_name)
    available = combo_options(spec)
    if available is None:
        return
    for name in wanted:
        if name not in available:
            hint = ", ".join(available[:10]) or "(なし)"
            die(f"{label}がバックエンドに見つかりません: {name}\n  利用可能: {hint}")


# --------------------------------------------------------------------------
# gws（Google 側）
# --------------------------------------------------------------------------

def show_cmd(cmd: list[str]) -> None:
    print(" ".join(shell_quote(part) for part in cmd))


def shell_quote(text: str) -> str:
    if text and re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", text):
        return text
    return "'" + text.replace("'", "'\\''") + "'"


def run_capture(cmd: list[str], failure_message: str) -> str:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        die(failure_message)
    return proc.stdout


def parse_json(payload: str, context: str) -> dict:
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError as exc:
        die(f"{context}の応答を JSON として解釈できませんでした: {exc}")
    if not isinstance(parsed, dict):
        die(f"{context}の応答が想定外の形式です: {payload}")
    return parsed


def compact_json(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def build_upload_cmd(output: str, drive_folder: str) -> list[str]:
    cmd = ["gws", "drive", "+upload", output]
    if drive_folder:
        cmd += ["--parent", drive_folder]
    return cmd + ["--format", "json"]


def build_permission_cmd(file_id: str) -> list[str]:
    # --params はパスパラメータ、--json はリクエストボディ。
    return [
        "gws", "drive", "permissions", "create",
        "--params", compact_json({"fileId": file_id}),
        "--json", compact_json({"role": "reader", "type": "anyone"}),
        "--format", "json",
    ]


def build_link_cmd(file_id: str) -> list[str]:
    return [
        "gws", "drive", "files", "get",
        "--params", compact_json({"fileId": file_id, "fields": "webViewLink"}),
        "--format", "json",
    ]


def build_allow_external_urls_cmd(spreadsheet: str) -> list[str]:
    """=IMAGE() が外部 URL を取りに行けるようにする。

    これを立てないと、API から入れた =IMAGE() はセル上で #REF! になり
    「Please use a desktop web browser to allow access to fetch data from
    external urls.」というエラーを返す。ブラウザでシートを開いて手で許可すれば
    消えるのだが、自動化の意味が薄れるので API 側で許可しておく。

    既に true でもエラーにならない（冪等）。
    """
    return [
        "gws", "sheets", "spreadsheets", "batchUpdate",
        "--params", compact_json({"spreadsheetId": spreadsheet}),
        "--json", compact_json({"requests": [{
            "updateSpreadsheetProperties": {
                "properties": {"importFunctionsExternalUrlAccessAllowed": True},
                "fields": "importFunctionsExternalUrlAccessAllowed",
            }
        }]}),
        "--format", "json",
    ]


def build_append_cmd(spreadsheet: str, sheet_name: str, row: list[str]) -> list[str]:
    # +append ヘルパはタブ名を指定できないので、生の API を叩く。
    # valueInputOption=USER_ENTERED でないと =IMAGE() が数式にならない。
    return [
        "gws", "sheets", "spreadsheets", "values", "append",
        "--params", compact_json({
            "spreadsheetId": spreadsheet,
            "range": f"{sheet_name}!A1",
            "valueInputOption": "USER_ENTERED",
        }),
        "--json", compact_json({"values": [row]}),
        "--format", "json",
    ]


def build_thumbnail(file_id: str) -> str:
    if not file_id:
        return ""
    return f'=IMAGE("{THUMBNAIL_URL_TEMPLATE.format(file_id=file_id)}")'


# --------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    load_dotenv(SCRIPT_DIR / ".env")
    args = build_parser().parse_args(argv)

    output_dir = os.environ.get("OUTPUT_DIR") or "./output"
    spreadsheet = args.spreadsheet or os.environ.get("SPREADSHEET_ID") or ""
    sheet_name = args.sheet_name or os.environ.get("SHEET_NAME") or DEFAULT_SHEET_NAME
    drive_folder = args.drive_folder or os.environ.get("DRIVE_FOLDER_ID") or ""
    comfy_url = args.comfy_url or os.environ.get("COMFY_URL") or DEFAULT_COMFY_URL
    timeout = args.timeout or int(os.environ.get("COMFY_TIMEOUT") or DEFAULT_TIMEOUT)

    loras = parse_lora_specs(args.lora)

    # --hifix-* を1つでも指定したら、--hifix を書き忘れていても有効にする。
    # 指定した値が無言で無視されるのが一番たちが悪いので。
    hifix_options = [args.hifix_scale, args.hifix_denoise, args.hifix_steps,
                     args.hifix_model, args.hifix_seed]
    hifix = args.hifix or any(option is not None for option in hifix_options)

    hifix_scale = args.hifix_scale if args.hifix_scale is not None else DEFAULT_HIFIX_SCALE
    hifix_denoise = args.hifix_denoise if args.hifix_denoise is not None else DEFAULT_HIFIX_DENOISE
    hifix_steps = args.hifix_steps if args.hifix_steps is not None else DEFAULT_HIFIX_STEPS
    hifix_model = args.hifix_model if args.hifix_model is not None else DEFAULT_HIFIX_MODEL

    seed = args.seed if args.seed is not None else secrets.randbelow(2**32)
    # hifix のシードを省略したらメインと同じ値にする。ここをランダムにすると
    # saa-agent.py と同じ「同じ seed でも再現しない」状態に戻ってしまう。
    hifix_seed = args.hifix_seed if args.hifix_seed is not None else seed

    now = datetime.now(timezone.utc)
    generated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    output = args.output or f"{output_dir.rstrip('/')}/{now.strftime('%Y%m%dT%H%M%SZ')}-{seed}.png"
    filename_prefix = f"comfy-direct/{now.strftime('%Y%m%dT%H%M%SZ')}-{seed}"

    workflow = build_workflow(
        args, seed, loras, hifix, hifix_scale, hifix_denoise,
        hifix_steps, hifix_model, hifix_seed, filename_prefix,
    )

    def build_row(drive_file_id: str, drive_link: str, prompt_id: str) -> list[str]:
        return [
            generated_at, str(seed), args.positive, args.negative, args.model,
            format_lora_column(loras), args.sampler, args.scheduler,
            str(args.cfg), str(args.steps), str(args.width), str(args.height),
            "TRUE" if hifix else "FALSE",
            # 高解像度化していない行に既定値を書くと記録として嘘になるので、無効時は空にする。
            str(hifix_scale) if hifix else "",
            str(hifix_denoise) if hifix else "",
            str(hifix_steps) if hifix else "",
            hifix_model if hifix else "",
            str(hifix_seed) if hifix else "",
            output, drive_file_id, drive_link, build_thumbnail(drive_file_id),
            prompt_id, TOOL_NAME,
        ]

    if args.dry_run:
        print("=== ワークフロー ===")
        print(json.dumps(workflow, indent=2, ensure_ascii=False))
        print()
        print("=== 実行するコマンド ===")
        print(f"POST {comfy_url.rstrip('/')}/prompt")
        drive_file_id, drive_link = "", ""
        if args.upload:
            show_cmd(build_upload_cmd(output, drive_folder))
            show_cmd(build_permission_cmd("<FILE_ID>"))
            show_cmd(build_link_cmd("<FILE_ID>"))
            drive_file_id = "<FILE_ID>"
            drive_link = "<WEB_VIEW_LINK>"
        if spreadsheet:
            if drive_file_id:
                show_cmd(build_allow_external_urls_cmd(spreadsheet))
            show_cmd(build_append_cmd(spreadsheet, sheet_name,
                                      build_row(drive_file_id, drive_link, "<PROMPT_ID>")))
        return 0

    if not args.no_validate:
        validate_choices(comfy_url, "CheckpointLoaderSimple", "ckpt_name", [args.model], "チェックポイント")
        validate_choices(comfy_url, "LoraLoader", "lora_name", [name for name, _, _ in loras], "LoRA")
        validate_choices(comfy_url, "KSampler", "sampler_name", [args.sampler], "サンプラー")
        validate_choices(comfy_url, "KSampler", "scheduler", [args.scheduler], "スケジューラ")
        if hifix:
            validate_choices(comfy_url, "UpscaleModelLoader", "model_name",
                             [hifix_model], "アップスケールモデル")

    print(f"生成中... seed={seed} output={output}", file=sys.stderr)
    # ログの読み出し位置の目印。ComfyUI のログはローカル時刻で記録されている。
    queued_at = datetime.now().isoformat()
    prompt_id = queue_prompt(comfy_url, workflow, str(uuid.uuid4()))
    image_info = wait_for_image(comfy_url, prompt_id, timeout)
    print(file=sys.stderr)  # ポーリングの \r を閉じる
    if loras:
        warn_unloaded_lora_keys(comfy_url, queued_at)
    download_image(comfy_url, image_info, Path(output))

    drive_file_id = ""
    drive_link = ""
    if args.upload:
        upload_out = run_capture(build_upload_cmd(output, drive_folder),
                                 "Google ドライブへのアップロードに失敗しました")
        drive_file_id = parse_json(upload_out, "アップロード").get("id", "")
        if not drive_file_id:
            die(f"アップロード結果から fileId を取得できませんでした: {upload_out}")

        # 公開しないと =IMAGE() が画像を取得できない。
        # ただしここが失敗しても記録自体の価値は失われないので、致命扱いにはしない。
        if subprocess.run(build_permission_cmd(drive_file_id),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
            warn("Drive の公開設定に失敗しました。サムネイルは表示されないかもしれません")

        link_out = run_capture(build_link_cmd(drive_file_id), "webViewLink の取得に失敗しました")
        drive_link = parse_json(link_out, "webViewLink 取得").get("webViewLink", "")

    if spreadsheet:
        if drive_file_id:
            # サムネイルを入れるときだけでよい。失敗しても行の記録価値は失われないので警告のみ。
            if subprocess.run(build_allow_external_urls_cmd(spreadsheet),
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode != 0:
                warn("外部 URL の許可設定に失敗しました。"
                     "サムネイルのセルが #REF! になる場合、シートをブラウザで開いて手で許可してください")

        append_cmd = build_append_cmd(spreadsheet, sheet_name,
                                      build_row(drive_file_id, drive_link, prompt_id))
        if subprocess.run(append_cmd, stdout=subprocess.DEVNULL).returncode != 0:
            die("スプレッドシートへの追記に失敗しました")
        print(f"記録しました: seed={seed} output={output}", file=sys.stderr)
    else:
        print(f"生成しました: seed={seed} output={output}"
              " (--spreadsheet が無いので記録はスキップ)", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
