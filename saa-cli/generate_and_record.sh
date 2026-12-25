#!/usr/bin/env bash
#
# SAA CLI で画像を生成し、生成条件を Google スプレッドシートに1行追記する（shell 版）。
#
# 同じ処理の Python 実装: ./generate_and_record.py
#
# 依存: bash 3.2+ / jq / coreutils (od, date) / python3 (saa-agent.py の実行用) / gws
#
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

# スプレッドシートの tool 列に入る値。Python 版と同じシートに混ざっても後から仕分けできる。
readonly TOOL_NAME='shell'

# saa-agent.py の終了コード（SKILL.md 準拠）
readonly SAA_EXIT_CONNECTION=1
readonly SAA_EXIT_AUTH=2
readonly SAA_EXIT_GENERATION=3
readonly SAA_EXIT_TIMEOUT=4
readonly SAA_EXIT_PARAMS=5

# build_upload_cmd の戻り値。bash 3.2 には nameref が無いのでグローバルで受け渡す。
UPLOAD_CMD=()

die() {
  printf 'エラー: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<'EOF'
使い方: generate_and_record.sh --positive <プロンプト> [オプション]

SAA CLI で画像を1枚生成し、生成条件をスプレッドシートに1行追記します。

必須:
  --positive TEXT       ポジティブプロンプト

生成パラメータ:
  --negative TEXT       ネガティブプロンプト (既定: 空)
  --model NAME          チェックポイント名 (既定: waiIllustriousSDXL_v160.safetensors)
  --sampler NAME        サンプラー (既定: euler_ancestral)
  --scheduler NAME      スケジューラ (既定: normal)
  --cfg FLOAT           CFG スケール (既定: 7.0)
  --steps INT           ステップ数 (既定: 28)
  --width INT           幅 (既定: 1024)
  --height INT          高さ (既定: 1360)
  --seed INT            シード。省略時は /dev/urandom から 32bit 整数を生成します。
                        saa-agent.py は使用したシードを出力しないため、このスクリプトは
                        必ず明示的なシードを渡します（-1 は使いません）。
  --api-address ADDR    ComfyUI/WebUI バックエンドのアドレス
                        (既定: saa-agent.py の既定値 127.0.0.1:58188)

出力と記録:
  --output PATH         出力 PNG のパス (既定: <OUTPUT_DIR>/<UTC時刻>-<seed>.png)
  --spreadsheet ID      追記先スプレッドシート ID (既定: 環境変数 SPREADSHEET_ID)
  --upload              生成した PNG を Google ドライブにアップロードし、
                        fileId と webViewLink も記録する（既定: 無効）
  --drive-folder ID     --upload 時のアップロード先フォルダ ID

その他:
  --dry-run             実行せず、実行予定のコマンドだけを表示する
  -h, --help            このヘルプを表示する

設定は .env（このスクリプトと同じディレクトリ）→ 環境変数 → コマンドライン引数
の順に優先されます。詳細は README.md を参照してください。
EOF
}

# 常に単一引用符で囲む。Python 版の shq() と完全に同じ出力になるようにしてあるので、
# --dry-run の結果を両実装で diff できる。
shq() {
  local s=$1
  local q="'\\''"
  printf "'%s'" "${s//\'/$q}"
}

show_cmd() {
  local out='' arg
  for arg in "$@"; do
    out="$out $(shq "$arg")"
  done
  printf '[dry-run]%s\n' "$out"
}

# .env を読む。すでに設定済みの環境変数は上書きしない（環境変数のほうが優先）。
load_dotenv() {
  local path=$1 line trimmed key value first last
  [[ -f $path ]] || return 0
  while IFS= read -r line || [[ -n $line ]]; do
    line=${line%$'\r'}
    trimmed=${line#"${line%%[![:space:]]*}"}
    if [[ -z $trimmed || $trimmed == \#* ]]; then
      continue
    fi
    if [[ $trimmed != *=* ]]; then
      continue
    fi
    key=${trimmed%%=*}
    value=${trimmed#*=}
    key=${key%"${key##*[![:space:]]}"}
    value=${value#"${value%%[![:space:]]*}"}
    value=${value%"${value##*[![:space:]]}"}
    if [[ ! $key =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
      continue
    fi
    # 値全体が同じ引用符で囲まれていれば外す
    if (( ${#value} >= 2 )); then
      first=${value:0:1}
      last=${value:${#value}-1:1}
      if [[ $first == "$last" && ( $first == '"' || $first == "'" ) ]]; then
        value=${value:1:${#value}-2}
      fi
    fi
    # 未設定のときだけ入れる
    if [[ -z ${!key+x} ]]; then
      export "$key=$value"
    fi
  done <"$path"
}

saa_exit_message() {
  case $1 in
    "$SAA_EXIT_CONNECTION") printf 'SAA バックエンドに接続できませんでした（--ws-address を確認してください）' ;;
    "$SAA_EXIT_AUTH")       printf 'SAA バックエンドの認証に失敗しました' ;;
    "$SAA_EXIT_GENERATION") printf '画像生成に失敗しました' ;;
    "$SAA_EXIT_TIMEOUT")    printf '画像生成がタイムアウトしました' ;;
    "$SAA_EXIT_PARAMS")     printf '生成パラメータが不正です' ;;
    *)                      printf '不明なエラーが発生しました' ;;
  esac
}

require_int() {
  [[ $2 =~ ^[+-]?[0-9]+$ ]] || die "$1 には整数を指定してください: $2"
}

require_float() {
  [[ $2 =~ ^[+-]?([0-9]+([.][0-9]*)?|[.][0-9]+)([eE][+-]?[0-9]+)?$ ]] \
    || die "$1 には数値を指定してください: $2"
}

need_value() {
  (( $2 >= 2 )) || die "$1 には値が必要です"
}

# 追記する1行を JSON 配列で組み立てる。
# プロンプトには "、\、改行、カンマが入りうるので、手書きのエスケープはせず jq に任せる。
# （gws の --values はカンマ区切りなのでプロンプトを載せられない。--json-values 一択。）
build_row() {
  jq -c -n \
    --arg generated_at "$1" \
    --arg seed "$2" \
    --arg positive "$3" \
    --arg negative "$4" \
    --arg model "$5" \
    --arg sampler "$6" \
    --arg scheduler "$7" \
    --arg cfg "$8" \
    --arg steps "$9" \
    --arg width "${10}" \
    --arg height "${11}" \
    --arg output "${12}" \
    --arg drive_file_id "${13}" \
    --arg drive_link "${14}" \
    --arg tool "$TOOL_NAME" \
    '[[$generated_at, $seed, $positive, $negative, $model, $sampler, $scheduler,
       $cfg, $steps, $width, $height, $output, $drive_file_id, $drive_link, $tool]]'
}

build_link_params() {
  jq -c -n --arg fileId "$1" '{fileId: $fileId, fields: "webViewLink"}'
}

# アップロードコマンドをグローバル配列 UPLOAD_CMD に組み立てる。
build_upload_cmd() {
  local file=$1 folder=$2
  UPLOAD_CMD=(gws drive +upload "$file")
  if [[ -n $folder ]]; then
    UPLOAD_CMD+=(--parent "$folder")
  fi
  UPLOAD_CMD+=(--format json)
}

main() {
  load_dotenv "$SCRIPT_DIR/.env"

  local saa_python=${SAA_PYTHON:-python3}
  local saa_agent=${SAA_AGENT:-./saa-agent.py}
  local ws_address=${WS_ADDRESS:-ws://127.0.0.1:51028}
  local output_dir=${OUTPUT_DIR:-./output}
  local spreadsheet=${SPREADSHEET_ID:-}
  local drive_folder=${DRIVE_FOLDER_ID:-}
  local api_address=${API_ADDRESS:-}

  local positive='' negative=''
  local model='waiIllustriousSDXL_v160.safetensors'
  local sampler='euler_ancestral'
  local scheduler='normal'
  local cfg='7.0'
  local steps='28'
  local width='1024'
  local height='1360'
  local seed='' output=''
  local upload=0 dry_run=0 has_positive=0
  local key val

  while (( $# > 0 )); do
    # --flag=value を --flag value に展開してから処理する（argparse と同じ書き味にするため）
    if [[ $1 == --*=* ]]; then
      key=${1%%=*}
      val=${1#*=}
      shift
      set -- "$key" "$val" "$@"
    fi
    case $1 in
      --positive)     need_value "$1" $#; positive=$2; has_positive=1; shift 2 ;;
      --negative)     need_value "$1" $#; negative=$2; shift 2 ;;
      --model)        need_value "$1" $#; model=$2; shift 2 ;;
      --sampler)      need_value "$1" $#; sampler=$2; shift 2 ;;
      --scheduler)    need_value "$1" $#; scheduler=$2; shift 2 ;;
      --cfg)          need_value "$1" $#; require_float "$1" "$2"; cfg=$2; shift 2 ;;
      --steps)        need_value "$1" $#; require_int "$1" "$2"; steps=$2; shift 2 ;;
      --width)        need_value "$1" $#; require_int "$1" "$2"; width=$2; shift 2 ;;
      --height)       need_value "$1" $#; require_int "$1" "$2"; height=$2; shift 2 ;;
      --seed)         need_value "$1" $#; require_int "$1" "$2"; seed=$2; shift 2 ;;
      --output)       need_value "$1" $#; output=$2; shift 2 ;;
      --spreadsheet)  need_value "$1" $#; spreadsheet=$2; shift 2 ;;
      --drive-folder) need_value "$1" $#; drive_folder=$2; shift 2 ;;
      --api-address)  need_value "$1" $#; api_address=$2; shift 2 ;;
      --upload)       upload=1; shift ;;
      --dry-run)      dry_run=1; shift ;;
      -h|--help)      usage; exit 0 ;;
      *)              usage >&2; die "不明な引数: $1" ;;
    esac
  done

  if (( ! has_positive )); then
    usage >&2
    die "--positive は必須です"
  fi
  [[ -n $spreadsheet ]] || die "追記先が分かりません。--spreadsheet か環境変数 SPREADSHEET_ID を設定してください"
  command -v jq >/dev/null 2>&1 || die "jq が必要です（brew install jq）"

  # saa-agent.py は使用したシードを報告しないので、こちらで決めて明示的に渡す。
  # $RANDOM は 15bit しかないため /dev/urandom から 32bit 取る。
  if [[ -z $seed ]]; then
    seed=$(od -An -N4 -tu4 </dev/urandom | tr -d '[:space:]')
  fi

  local generated_at
  generated_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)

  if [[ -z $output ]]; then
    output="${output_dir%/}/$(date -u +%Y%m%dT%H%M%SZ)-${seed}.png"
  fi

  local saa_cmd=(
    "$saa_python" "$saa_agent"
    --ws-address "$ws_address"
    --positive "$positive"
    --negative "$negative"
    --model "$model"
    --sampler "$sampler"
    --scheduler "$scheduler"
    --cfg "$cfg"
    --steps "$steps"
    --width "$width"
    --height "$height"
    --seed "$seed"
    --output "$output"
  )
  if [[ -n $api_address ]]; then
    saa_cmd+=(--api-address "$api_address")
  fi

  local drive_file_id='' drive_link=''
  local row

  if (( dry_run )); then
    show_cmd "${saa_cmd[@]}"
    if (( upload )); then
      build_upload_cmd "$output" "$drive_folder"
      show_cmd "${UPLOAD_CMD[@]}"
      show_cmd gws drive files get --params "$(build_link_params '<FILE_ID>')" --format json
      drive_file_id='<FILE_ID>'
      drive_link='<WEB_VIEW_LINK>'
    fi
    row=$(build_row "$generated_at" "$seed" "$positive" "$negative" \
      "$model" "$sampler" "$scheduler" "$cfg" "$steps" "$width" "$height" \
      "$output" "$drive_file_id" "$drive_link")
    show_cmd gws sheets +append \
      --spreadsheet "$spreadsheet" \
      --json-values "$row" \
      --format json
    return 0
  fi

  mkdir -p -- "$(dirname -- "$output")"

  printf '生成中... seed=%s output=%s\n' "$seed" "$output" >&2
  local saa_status=0
  "${saa_cmd[@]}" || saa_status=$?
  if (( saa_status != 0 )); then
    printf 'エラー: %s (saa-agent.py exit=%d)\n' "$(saa_exit_message "$saa_status")" "$saa_status" >&2
    exit "$saa_status"
  fi

  if (( upload )); then
    build_upload_cmd "$output" "$drive_folder"
    local upload_json link_json
    if ! upload_json=$("${UPLOAD_CMD[@]}"); then
      die "Google ドライブへのアップロードに失敗しました"
    fi
    drive_file_id=$(printf '%s' "$upload_json" | jq -r '.id // empty')
    [[ -n $drive_file_id ]] || die "アップロード結果から fileId を取得できませんでした: $upload_json"

    if ! link_json=$(gws drive files get --params "$(build_link_params "$drive_file_id")" --format json); then
      die "webViewLink の取得に失敗しました"
    fi
    drive_link=$(printf '%s' "$link_json" | jq -r '.webViewLink // empty')
  fi

  row=$(build_row "$generated_at" "$seed" "$positive" "$negative" \
    "$model" "$sampler" "$scheduler" "$cfg" "$steps" "$width" "$height" \
    "$output" "$drive_file_id" "$drive_link")

  gws sheets +append \
    --spreadsheet "$spreadsheet" \
    --json-values "$row" \
    --format json >/dev/null

  printf '記録しました: seed=%s output=%s\n' "$seed" "$output" >&2
}

main "$@"
