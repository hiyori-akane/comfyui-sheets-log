#!/usr/bin/env bash
# ComfyUI にも Google にも繋がずに、生成〜記録の経路を検証する。
#
#   ./tests/run_tests.sh              検証する
#   UPDATE_GOLDEN=1 ./tests/run_tests.sh   期待値を作り直す
#
# 検証しているのは次の4点。
#   1. ワークフローのグラフが意図どおりに組めているか（LoRA 0/1/2本 × hifix あり/なし）
#   2. LoRA が数珠つなぎになり、最終段が CLIPTextEncode と KSampler に繋がっているか
#   3. hifix の2パス目のシードがメインのシードと一致するか（＝再現性があるか）
#   4. gws を正しい順序で呼び、=IMAGE() を含む行を追記しているか

set -euo pipefail

TESTS_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ROOT_DIR=$(dirname -- "$TESTS_DIR")
SCRIPT="$ROOT_DIR/generate_and_record_comfy.py"
GOLDEN_DIR="$TESTS_DIR/golden"
TMP_DIR="$TESTS_DIR/tmp"
STUB_PORT=8199

rm -rf -- "$TMP_DIR"
mkdir -p -- "$TMP_DIR" "$GOLDEN_DIR"

pass=0
fail=0

ok()   { printf '  ok   %s\n' "$1"; pass=$((pass + 1)); }
ng()   { printf '  FAIL %s\n' "$1"; fail=$((fail + 1)); }

# --dry-run の出力からワークフロー JSON だけを取り出す。
# filename_prefix には実行時刻が入るので伏せ字にしないと毎回差分が出る。
extract_workflow() {
  python3 - "$@" <<'PY'
import json, subprocess, sys
out = subprocess.run([sys.executable, *sys.argv[1:]], capture_output=True, text=True)
if out.returncode != 0:
    sys.stderr.write(out.stdout + out.stderr)
    sys.exit(out.returncode)
text = out.stdout
body = text[text.index("{"):text.rindex("}") + 1]
workflow = json.loads(body)
for node in workflow.values():
    prefix = node["inputs"].get("filename_prefix")
    if prefix is not None:
        node["inputs"]["filename_prefix"] = "<PREFIX>"
print(json.dumps(workflow, indent=2, ensure_ascii=False, sort_keys=True))
PY
}

golden_case() {
  local name=$1; shift
  local actual="$TMP_DIR/$name.json"
  local expected="$GOLDEN_DIR/$name.json"

  extract_workflow "$SCRIPT" --dry-run --seed 42 "$@" >"$actual"

  if [[ ${UPDATE_GOLDEN:-} == 1 ]]; then
    cp -- "$actual" "$expected"
    printf '  updated %s\n' "$name"
    return 0
  fi

  if [[ ! -f $expected ]]; then
    ng "$name (期待値がありません。UPDATE_GOLDEN=1 で作成してください)"
    return 0
  fi

  if diff -u -- "$expected" "$actual" >"$TMP_DIR/$name.diff"; then
    ok "$name"
  else
    ng "$name"
    sed -n '1,40p' -- "$TMP_DIR/$name.diff"
  fi
}

echo "== ワークフローのゴールデンテスト =="
golden_case lora0_plain   --positive "1girl, pink hair" --negative "bad hands"
golden_case lora1_plain   --positive "1girl" --lora "styleA.safetensors:0.8"
golden_case lora2_plain   --positive "1girl" --lora "styleA.safetensors:0.8" --lora "charB.safetensors:0.6:0.4"
golden_case lora0_hifix   --positive "1girl" --hifix
golden_case lora2_hifix   --positive "1girl" --lora "styleA.safetensors" --lora "charB.safetensors:0.5" --hifix --hifix-scale 1.5
golden_case tricky_prompt --positive $'1girl, "quoted", back\\slash, 日本語\nsecond line'

echo "== グラフの不変条件 =="
python3 - "$SCRIPT" <<'PY'
import json, subprocess, sys

script = sys.argv[1]

def workflow(*extra):
    out = subprocess.run(
        [sys.executable, script, "--dry-run", "--seed", "42", "--positive", "1girl", *extra],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out[out.index("{"):out.rindex("}") + 1])

def find(wf, class_type):
    return [(nid, n) for nid, n in wf.items() if n["class_type"] == class_type]

failures = []

def check(label, condition):
    print(f"  {'ok  ' if condition else 'FAIL'} {label}")
    if not condition:
        failures.append(label)

# LoRA が数珠つなぎになっていること
wf = workflow("--lora", "styleA.safetensors:0.8", "--lora", "charB.safetensors:0.6:0.4")
loras = sorted(find(wf, "LoraLoader"), key=lambda kv: int(kv[0]))
check("LoraLoader が2つある", len(loras) == 2)
first_id, first = loras[0]
second_id, second = loras[1]
check("2つ目の LoRA が1つ目の MODEL を受けている", second["inputs"]["model"] == [first_id, 0])
check("2つ目の LoRA が1つ目の CLIP を受けている", second["inputs"]["clip"] == [second_id and first_id, 1])
check("CLIP 側の重みを省略すると MODEL 側と同値になる",
      first["inputs"]["strength_model"] == first["inputs"]["strength_clip"] == 0.8)
check("CLIP 側の重みを明示すると別値になる",
      (second["inputs"]["strength_model"], second["inputs"]["strength_clip"]) == (0.6, 0.4))

# 最終段の LoRA が下流に繋がっていること（途中で切れていると LoRA が効かない）
for _, node in find(wf, "CLIPTextEncode"):
    check("CLIPTextEncode が最終段の LoRA の CLIP を使っている", node["inputs"]["clip"] == [second_id, 1])
for _, node in find(wf, "KSampler"):
    check("KSampler が最終段の LoRA の MODEL を使っている", node["inputs"]["model"] == [second_id, 0])

# hifix の2パス目のシードがメインと一致すること（これが直叩き版の存在理由）
wf = workflow("--hifix")
samplers = sorted(find(wf, "KSampler"), key=lambda kv: int(kv[0]))
check("KSampler が2つある", len(samplers) == 2)
check("2パス目のシードがメインと同じ", samplers[1][1]["inputs"]["seed"] == 42 == samplers[0][1]["inputs"]["seed"])
check("2パス目の denoise が 1.0 未満", samplers[1][1]["inputs"]["denoise"] < 1.0)
check("--hifix-seed を明示すれば別のシードになる",
      sorted(find(workflow("--hifix", "--hifix-seed", "999"), "KSampler"),
             key=lambda kv: int(kv[0]))[1][1]["inputs"]["seed"] == 999)

# hifix の寸法
wf = workflow("--hifix", "--hifix-scale", "1.5", "--width", "1024", "--height", "1360")
scale = find(wf, "ImageScale")[0][1]["inputs"]
check("ImageScale が倍率どおりの寸法になっている",
      (scale["width"], scale["height"]) == (1536, 2040))

# hifix なしのときは余計なノードが出ないこと
wf = workflow()
check("hifix なしでアップスケール系ノードが無い",
      not find(wf, "UpscaleModelLoader") and not find(wf, "ImageScale"))

sys.exit(1 if failures else 0)
PY
graph_status=$?
if [[ $graph_status -eq 0 ]]; then pass=$((pass + 1)); else fail=$((fail + 1)); fi

echo "== 通しの経路（ComfyUI と gws をスタブに差し替え） =="
export PATH="$TESTS_DIR/stub:$PATH"
export STUB_LOG="$TMP_DIR/gws.log"
# スタブサーバを起動する前に export しておかないと、サーバ側に環境変数が渡らない。
export COMFY_STUB_DUMP="$TMP_DIR/submitted.json"
: >"$STUB_LOG"

python3 "$TESTS_DIR/comfy_stub.py" "$STUB_PORT" &
stub_pid=$!
trap 'kill "$stub_pid" 2>/dev/null || true' EXIT

for _ in $(seq 1 50); do
  if curl -s -m 1 "http://127.0.0.1:$STUB_PORT/object_info/KSampler" >/dev/null 2>&1; then break; fi
  sleep 0.1
done

if python3 "$SCRIPT" \
    --positive "1girl, pink hair" \
    --lora "styleA.safetensors:0.8" \
    --hifix \
    --seed 12345 \
    --output "$TMP_DIR/out.png" \
    --comfy-url "http://127.0.0.1:$STUB_PORT" \
    --upload --drive-folder FAKE_FOLDER \
    --spreadsheet FAKE_SPREADSHEET \
    >"$TMP_DIR/e2e.out" 2>"$TMP_DIR/e2e.err"; then
  ok "通しの実行が成功した"
else
  ng "通しの実行が失敗した"
  cat -- "$TMP_DIR/e2e.err"
fi

[[ -s $TMP_DIR/out.png ]] && ok "画像が保存された" || ng "画像が保存されなかった"

# gws の呼び出し順序。アップロードより後、リンク取得より前に公開しないと意味がない。
order=$(python3 -c "
import json,sys
KNOWN=[(['drive','+upload'],'upload'),
       (['drive','permissions','create'],'permissions'),
       (['drive','files','get'],'link'),
       (['sheets','spreadsheets','batchUpdate'],'allow-external'),
       (['sheets','spreadsheets','values','append'],'append')]
calls=[json.loads(l)['args'] for l in open(sys.argv[1],encoding='utf-8') if l.strip()]
def label(c):
    for prefix,name in KNOWN:
        if c[:len(prefix)]==prefix: return name
    return '?'+'/'.join(c[:3])
print(' '.join(label(c) for c in calls))
" "$STUB_LOG")
expected_order="upload permissions link allow-external append"
if [[ $order == "$expected_order" ]]; then
  ok "gws を正しい順序で呼んだ ($order)"
else
  ng "gws の呼び出し順序が違う: 期待=$expected_order 実際=$order"
fi

# 追記した行の中身を検証する。ログには JSON エスケープされた形で入っているので、
# 文字列 grep ではなく実際にパースして確かめる。
if python3 - "$STUB_LOG" <<'PY'
import json, sys

calls = [json.loads(line)["args"] for line in open(sys.argv[1], encoding="utf-8") if line.strip()]

append = next((c for c in calls if c[:4] == ["sheets", "spreadsheets", "values", "append"]), None)
assert append, "sheets append の呼び出しが無い"

params = json.loads(append[append.index("--params") + 1])
row = json.loads(append[append.index("--json") + 1])["values"][0]

problems = []
if params.get("valueInputOption") != "USER_ENTERED":
    problems.append(f"valueInputOption が USER_ENTERED でない: {params.get('valueInputOption')}")
if not params.get("range", "").startswith("ComfyUI!"):
    problems.append(f"range のタブ名が違う: {params.get('range')}")
if len(row) != 24:
    problems.append(f"列数が 24 でない: {len(row)}")
if row[21] != '=IMAGE("https://lh3.googleusercontent.com/d/FAKE_FILE_ID")':
    problems.append(f"サムネイルの数式が違う: {row[21]!r}")
if row[5] != "styleA.safetensors:0.8:0.8":
    problems.append(f"lora 列が違う: {row[5]!r}")
if row[1] != "12345" or row[17] != "12345":
    problems.append(f"seed と hifix_seed が一致しない: {row[1]!r} / {row[17]!r}")
if row[23] != "comfy":
    problems.append(f"tool 列が違う: {row[23]!r}")

for problem in problems:
    print(f"    - {problem}", file=sys.stderr)
sys.exit(1 if problems else 0)
PY
then
  ok "追記した行の中身が正しい（24列・USER_ENTERED・=IMAGE()・seed 一致）"
else
  ng "追記した行の中身が想定と違う"
fi

# 実際に ComfyUI へ投げたワークフローが LoRA を含んでいるか
if python3 -c "
import json,sys
wf=json.load(open('$TMP_DIR/submitted.json'))
sys.exit(0 if any(n['class_type']=='LoraLoader' for n in wf.values()) else 1)
"; then
  ok "投げたワークフローに LoraLoader が含まれている"
else
  ng "投げたワークフローに LoraLoader が無い"
fi

# 存在しない LoRA を弾けるか
if python3 "$SCRIPT" --positive x --lora "nonexistent.safetensors" \
    --comfy-url "http://127.0.0.1:$STUB_PORT" --output "$TMP_DIR/ng.png" \
    >/dev/null 2>"$TMP_DIR/validate.err"; then
  ng "存在しない LoRA を弾けなかった"
else
  grep -q "LoRAがバックエンドに見つかりません" -- "$TMP_DIR/validate.err" \
    && ok "存在しない LoRA を生成前に弾いた（旧形式の Combo）" \
    || ng "弾いたがメッセージが想定と違う"
fi

# UpscaleModelLoader は ["COMBO", {"options": [...]}] という新形式で選択肢を返す。
# 旧形式しか読めないと、ここが黙って素通りしてしまう。
if python3 "$SCRIPT" --positive x --hifix --hifix-model "nonexistent.pth" \
    --comfy-url "http://127.0.0.1:$STUB_PORT" --output "$TMP_DIR/ng2.png" \
    >/dev/null 2>"$TMP_DIR/validate2.err"; then
  ng "存在しないアップスケールモデルを弾けなかった（新形式の Combo を読めていない）"
else
  grep -q "アップスケールモデルがバックエンドに見つかりません" -- "$TMP_DIR/validate2.err" \
    && ok "存在しないアップスケールモデルを生成前に弾いた（新形式の Combo）" \
    || ng "弾いたがメッセージが想定と違う"
fi

# 非互換な LoRA は ComfyUI 側でエラーにならず、生成結果が LoRA 無しと同一になるだけ。
# 唯一の手がかりが ComfyUI のログなので、そこを拾えているかを別インスタンスで確認する。
COMFY_STUB_LORA_UNLOADED=1 python3 "$TESTS_DIR/comfy_stub.py" $((STUB_PORT + 1)) &
warn_pid=$!
trap 'kill "$stub_pid" "$warn_pid" 2>/dev/null || true' EXIT
for _ in $(seq 1 50); do
  if curl -s -m 1 "http://127.0.0.1:$((STUB_PORT + 1))/object_info/KSampler" >/dev/null 2>&1; then break; fi
  sleep 0.1
done

python3 "$SCRIPT" --positive x --lora "styleA.safetensors" --seed 1 \
  --output "$TMP_DIR/unloaded.png" \
  --comfy-url "http://127.0.0.1:$((STUB_PORT + 1))" \
  >/dev/null 2>"$TMP_DIR/unloaded.err" || true
if grep -q "LoRA のキーが 2 個読み込まれませんでした" -- "$TMP_DIR/unloaded.err"; then
  ok "LoRA が適用されなかったことを検出して警告した"
else
  ng "LoRA 未適用の警告が出ない"
  cat -- "$TMP_DIR/unloaded.err"
fi

echo
printf '合計: %d ok / %d fail\n' "$pass" "$fail"
[[ $fail -eq 0 ]]
