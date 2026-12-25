#!/usr/bin/env python3
"""SAA CLI で画像を生成し、生成条件を Google スプレッドシートに1行追記する（Python 版）。

同じ処理の shell 実装: ./generate_and_record.sh

shell 版と比較するためのものなので、叩く外部コマンドは shell 版と完全に同じにしてある。
同じ引数を渡せば同じコマンド列が同じ順序で実行される（tests/run_parity_test.sh で検証）。

依存: python3 のみ（標準ライブラリだけで動く。pip install は不要）
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import NoReturn

SCRIPT_DIR = Path(__file__).resolve().parent

# スプレッドシートの tool 列に入る値。shell 版と同じシートに混ざっても後から仕分けできる。
TOOL_NAME = "python"

# saa-agent.py の終了コード（SKILL.md 準拠）
SAA_EXIT_MESSAGES = {
    1: "SAA バックエンドに接続できませんでした（--ws-address を確認してください）",
    2: "SAA バックエンドの認証に失敗しました",
    3: "画像生成に失敗しました",
    4: "画像生成がタイムアウトしました",
    5: "生成パラメータが不正です",
}
SAA_UNKNOWN_ERROR = "不明なエラーが発生しました"


def die(message: str) -> NoReturn:
    print(f"エラー: {message}", file=sys.stderr)
    raise SystemExit(1)


def shq(value: str) -> str:
    """常に単一引用符で囲む。shell 版の shq() と完全に同じ出力になる。"""
    return "'" + value.replace("'", "'\\''") + "'"


def show_cmd(cmd: list[str]) -> None:
    print("[dry-run] " + " ".join(shq(arg) for arg in cmd))


def load_dotenv(path: Path) -> None:
    """.env を読む。すでに設定済みの環境変数は上書きしない（環境変数のほうが優先）。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip("\r").lstrip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.rstrip()
        value = value.strip()
        if not key.isidentifier():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def int_str(value: str) -> str:
    """整数として妥当か検証しつつ、元の文字列のまま返す。

    int にしてから str に戻すと "007" が "7" になり shell 版と出力がずれるため、
    検証だけして値は触らない。
    """
    int(value)
    return value


def float_str(value: str) -> str:
    """浮動小数点として妥当か検証しつつ、元の文字列のまま返す（理由は int_str と同じ）。"""
    float(value)
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="generate_and_record.py",
        description="SAA CLI で画像を1枚生成し、生成条件をスプレッドシートに1行追記します。",
        epilog=(
            "設定は .env（このスクリプトと同じディレクトリ）→ 環境変数 → "
            "コマンドライン引数の順に優先されます。詳細は README.md を参照してください。"
        ),
    )
    parser.add_argument("--positive", required=True, help="ポジティブプロンプト")
    parser.add_argument("--negative", default="", help="ネガティブプロンプト (既定: 空)")
    parser.add_argument(
        "--model",
        default="waiIllustriousSDXL_v160.safetensors",
        help="チェックポイント名 (既定: %(default)s)",
    )
    parser.add_argument("--sampler", default="euler_ancestral", help="サンプラー (既定: %(default)s)")
    parser.add_argument("--scheduler", default="normal", help="スケジューラ (既定: %(default)s)")
    parser.add_argument("--cfg", type=float_str, default="7.0", help="CFG スケール (既定: %(default)s)")
    parser.add_argument("--steps", type=int_str, default="28", help="ステップ数 (既定: %(default)s)")
    parser.add_argument("--width", type=int_str, default="1024", help="幅 (既定: %(default)s)")
    parser.add_argument("--height", type=int_str, default="1360", help="高さ (既定: %(default)s)")
    parser.add_argument(
        "--seed",
        type=int_str,
        default=None,
        help=(
            "シード。省略時は os の CSPRNG から 32bit 整数を生成します。"
            "saa-agent.py は使用したシードを出力しないため、このスクリプトは"
            "必ず明示的なシードを渡します（-1 は使いません）。"
        ),
    )
    parser.add_argument(
        "--output", default=None, help="出力 PNG のパス (既定: <OUTPUT_DIR>/<UTC時刻>-<seed>.png)"
    )
    parser.add_argument(
        "--spreadsheet", default=None, help="追記先スプレッドシート ID (既定: 環境変数 SPREADSHEET_ID)"
    )
    parser.add_argument(
        "--api-address",
        default=None,
        help="ComfyUI/WebUI バックエンドのアドレス (既定: saa-agent.py の既定値 127.0.0.1:58188)",
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="生成した PNG を Google ドライブにアップロードし、fileId と webViewLink も記録する",
    )
    parser.add_argument("--drive-folder", default=None, help="--upload 時のアップロード先フォルダ ID")
    parser.add_argument(
        "--dry-run", action="store_true", help="実行せず、実行予定のコマンドだけを表示する"
    )
    return parser


def build_row(
    generated_at: str,
    seed: str,
    args: argparse.Namespace,
    output: str,
    drive_file_id: str,
    drive_link: str,
) -> str:
    """追記する1行を JSON 配列にする。

    gws の --values はカンマ区切りなので、カンマを含むプロンプトを載せられない。
    --json-values を使い、エスケープは json モジュールに任せる。
    separators / ensure_ascii は shell 版の `jq -c` と同じ出力になるよう指定している。
    """
    row = [
        generated_at,
        seed,
        args.positive,
        args.negative,
        args.model,
        args.sampler,
        args.scheduler,
        args.cfg,
        args.steps,
        args.width,
        args.height,
        output,
        drive_file_id,
        drive_link,
        TOOL_NAME,
    ]
    return json.dumps([row], separators=(",", ":"), ensure_ascii=False)


def build_link_params(file_id: str) -> str:
    return json.dumps(
        {"fileId": file_id, "fields": "webViewLink"}, separators=(",", ":"), ensure_ascii=False
    )


def build_upload_cmd(output: str, drive_folder: str) -> list[str]:
    cmd = ["gws", "drive", "+upload", output]
    if drive_folder:
        cmd += ["--parent", drive_folder]
    cmd += ["--format", "json"]
    return cmd


def run_capture(cmd: list[str], failure_message: str) -> str:
    """外部コマンドを実行して stdout を返す。cmd はリストなのでシェル解釈が入らない。"""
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


def main(argv: list[str]) -> int:
    load_dotenv(SCRIPT_DIR / ".env")
    args = build_parser().parse_args(argv)

    saa_python = os.environ.get("SAA_PYTHON") or "python3"
    saa_agent = os.environ.get("SAA_AGENT") or "./saa-agent.py"
    ws_address = os.environ.get("WS_ADDRESS") or "ws://127.0.0.1:51028"
    output_dir = os.environ.get("OUTPUT_DIR") or "./output"
    spreadsheet = args.spreadsheet or os.environ.get("SPREADSHEET_ID") or ""
    drive_folder = args.drive_folder or os.environ.get("DRIVE_FOLDER_ID") or ""
    api_address = args.api_address or os.environ.get("API_ADDRESS") or ""

    if not spreadsheet:
        die("追記先が分かりません。--spreadsheet か環境変数 SPREADSHEET_ID を設定してください")

    # saa-agent.py は使用したシードを報告しないので、こちらで決めて明示的に渡す。
    seed = args.seed if args.seed is not None else str(secrets.randbelow(2**32))

    now = datetime.now(timezone.utc)
    generated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    output = args.output or f"{output_dir.rstrip('/')}/{now.strftime('%Y%m%dT%H%M%SZ')}-{seed}.png"

    saa_cmd = [
        saa_python,
        saa_agent,
        "--ws-address", ws_address,
        "--positive", args.positive,
        "--negative", args.negative,
        "--model", args.model,
        "--sampler", args.sampler,
        "--scheduler", args.scheduler,
        "--cfg", args.cfg,
        "--steps", args.steps,
        "--width", args.width,
        "--height", args.height,
        "--seed", seed,
        "--output", output,
    ]
    if api_address:
        saa_cmd += ["--api-address", api_address]

    drive_file_id = ""
    drive_link = ""

    if args.dry_run:
        show_cmd(saa_cmd)
        if args.upload:
            show_cmd(build_upload_cmd(output, drive_folder))
            show_cmd(
                ["gws", "drive", "files", "get", "--params", build_link_params("<FILE_ID>"),
                 "--format", "json"]
            )
            drive_file_id = "<FILE_ID>"
            drive_link = "<WEB_VIEW_LINK>"
        row = build_row(generated_at, seed, args, output, drive_file_id, drive_link)
        show_cmd(
            ["gws", "sheets", "+append", "--spreadsheet", spreadsheet,
             "--json-values", row, "--format", "json"]
        )
        return 0

    Path(output).parent.mkdir(parents=True, exist_ok=True)

    print(f"生成中... seed={seed} output={output}", file=sys.stderr)
    saa_status = subprocess.run(saa_cmd).returncode
    if saa_status != 0:
        message = SAA_EXIT_MESSAGES.get(saa_status, SAA_UNKNOWN_ERROR)
        print(f"エラー: {message} (saa-agent.py exit={saa_status})", file=sys.stderr)
        return saa_status

    if args.upload:
        upload_out = run_capture(
            build_upload_cmd(output, drive_folder), "Google ドライブへのアップロードに失敗しました"
        )
        drive_file_id = parse_json(upload_out, "アップロード").get("id", "")
        if not drive_file_id:
            die(f"アップロード結果から fileId を取得できませんでした: {upload_out}")

        link_out = run_capture(
            ["gws", "drive", "files", "get", "--params", build_link_params(drive_file_id),
             "--format", "json"],
            "webViewLink の取得に失敗しました",
        )
        drive_link = parse_json(link_out, "webViewLink 取得").get("webViewLink", "")

    row = build_row(generated_at, seed, args, output, drive_file_id, drive_link)
    append_cmd = [
        "gws", "sheets", "+append",
        "--spreadsheet", spreadsheet,
        "--json-values", row,
        "--format", "json",
    ]
    if subprocess.run(append_cmd, stdout=subprocess.DEVNULL).returncode != 0:
        die("スプレッドシートへの追記に失敗しました")

    print(f"記録しました: seed={seed} output={output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
