#!/usr/bin/env bash
#
# shell 版と Python 版が「同じ引数を渡せば同じ外部コマンドを同じ順序で呼ぶ」ことを検証する。
#
# 本物の SAA バックエンドにも Google にも繋がずに実行できるよう、PATH の先頭に偽の gws を、
# SAA_AGENT に偽の saa-agent.py を差し込み、両実装が記録した argv ログを diff する。
#
set -euo pipefail

TESTS_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
TOOL_DIR=$(dirname -- "$TESTS_DIR")
TMP_DIR="$TESTS_DIR/tmp"

SH_IMPL="$TOOL_DIR/generate_and_record.sh"
PY_IMPL="$TOOL_DIR/generate_and_record.py"

rm -rf -- "$TMP_DIR"
mkdir -p -- "$TMP_DIR"

# 偽 gws を優先させる。.env の影響を受けないよう設定値はすべて明示的に export する。
export PATH="$TESTS_DIR/stub:$PATH"
export SAA_PYTHON=python3
export SAA_AGENT="$TESTS_DIR/stub/saa-agent.py"
export WS_ADDRESS='ws://127.0.0.1:51028'
export SPREADSHEET_ID='FAKE_SPREADSHEET_ID'
export DRIVE_FOLDER_ID=''
export OUTPUT_DIR="$TMP_DIR/output"

# カンマ・ダブルクォート・バックスラッシュ・改行・日本語を全部含める。
# gws の --values（カンマ区切り）ではこの手のプロンプトを載せられないので、
# --json-values が壊れないことをここで担保する。
TRICKY_PROMPT=$'1girl, "pink hair", solo\nmasterpiece \\ backslash, 日本語'
TRICKY_NEGATIVE=$'worst quality, "bad hands"'

FAILED=0

# 実装ごとに違って当然の部分（実行時刻、tool 列）を伏せ字にしてから比較する。
normalize() {
  sed -E \
    -e 's/[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z/<TS>/g' \
    -e 's/[0-9]{8}T[0-9]{6}Z/<TSC>/g' \
    -e 's/,"(shell|python)"\]\]/,"<TOOL>"]]/g' \
    -- "$1"
}

report() {
  local name=$1 status=$2
  if (( status == 0 )); then
    printf 'ok   - %s\n' "$name"
  else
    printf 'FAIL - %s\n' "$name"
    FAILED=1
  fi
}

# 両実装を同じ引数で実行し、偽 CLI に届いた argv 列を比較する。
compare_invocations() {
  local name=$1
  shift

  local sh_log="$TMP_DIR/$name.shell.log"
  local py_log="$TMP_DIR/$name.python.log"

  STUB_LOG="$sh_log" "$SH_IMPL" "$@" >"$TMP_DIR/$name.shell.out" 2>"$TMP_DIR/$name.shell.err"
  STUB_LOG="$py_log" "$PY_IMPL" "$@" >"$TMP_DIR/$name.python.out" 2>"$TMP_DIR/$name.python.err"

  local status=0
  if ! diff -u <(normalize "$sh_log") <(normalize "$py_log") >"$TMP_DIR/$name.diff"; then
    status=1
    printf '%s\n' "--- $name の差分 ---" >&2
    cat -- "$TMP_DIR/$name.diff" >&2
  fi
  report "$name: 外部コマンドの呼び出しが一致する" "$status"
}

# --dry-run の出力そのものを比較する（shq() が両実装で同じ引用規則になっているかの確認も兼ねる）。
compare_dry_run() {
  local name=$1
  shift

  local sh_out="$TMP_DIR/$name.shell.out" py_out="$TMP_DIR/$name.python.out"

  STUB_LOG="$TMP_DIR/$name.unused.log" "$SH_IMPL" --dry-run "$@" >"$sh_out"
  STUB_LOG="$TMP_DIR/$name.unused.log" "$PY_IMPL" --dry-run "$@" >"$py_out"

  local status=0
  if ! diff -u <(normalize "$sh_out") <(normalize "$py_out") >"$TMP_DIR/$name.diff"; then
    status=1
    printf '%s\n' "--- $name の差分 ---" >&2
    cat -- "$TMP_DIR/$name.diff" >&2
  fi
  report "$name: --dry-run の出力が一致する" "$status"

  # dry-run では外部コマンドを一切呼ばない
  local no_call=0
  [[ -f "$TMP_DIR/$name.unused.log" ]] && no_call=1
  report "$name: --dry-run で外部コマンドを呼ばない" "$no_call"
}

# --output を渡さず、既定の出力パス規則も一致することを確認する。
compare_invocations basic \
  --positive "$TRICKY_PROMPT" \
  --negative "$TRICKY_NEGATIVE" \
  --seed 12345 \
  --api-address 127.0.0.1:8000

compare_invocations upload \
  --positive "$TRICKY_PROMPT" \
  --seed 999 \
  --cfg 5.5 \
  --steps 30 \
  --width 832 \
  --height 1216 \
  --upload \
  --drive-folder FAKE_FOLDER_ID

compare_dry_run dryrun \
  --positive "$TRICKY_PROMPT" \
  --seed 42 \
  --output "$TMP_DIR/output/fixed.png" \
  --upload

# 画像が実際に書き出されているか（偽 saa-agent.py が --output を受け取れているか）
generated=$(find "$TMP_DIR/output" -name '*.png' 2>/dev/null | wc -l | tr -d ' ')
if [[ $generated -ge 1 ]]; then
  report "生成物が --output のパスに作られる" 0
else
  report "生成物が --output のパスに作られる" 1
fi

if (( FAILED )); then
  printf '\nパリティテストに失敗しました。詳細は %s を確認してください。\n' "$TMP_DIR" >&2
  exit 1
fi

printf '\nすべてのパリティテストに成功しました。\n'
