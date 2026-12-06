#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="${SCRIPT_DIR}/configs"
IMAGE="${HISI3403_SVP_DOCKER_IMAGE:-hisi3403-svp-tools:6.10-b600-cpu-gpu-r1}"
QUANTIZATION_METHOD="ptq"
GFPQ_PARAM_FILE=""

MODEL_PATH=""
IMAGE_LIST_PATH=""
INPUT_SHAPE=""
INSERT_OP_CONF="${CONFIG_DIR}/insert_op.cfg"
OUTPUT_PREFIX=""
SOC_VERSION="SS928V100"
COMPILE_MODE="6"
OUTPUT_TYPE="FP32"
QUANT_MODE="1"
HIGH_PRECISION_LAYER=""
ONLINE_MODEL_TYPE="0"
WEIGHT_QUANT_PER_CHANNEL="1"
MATMUL_PER_CHANNEL_ENABLE="1"
ALL_BATCH_QUANT_TOGETHER_ENABLE="1"
SOFTMAX_OPTIMIZE_ENABLE="1"
DRY_RUN=0

usage() {
    cat <<'EOF'
用法：
  bash export_svpnnn_om.sh --model model.onnx --image_list ref_img_list.txt [参数]

参数：
  --quantization_method <ptq|qat>（默认 ptq）
  --gfpq_param_file <QAT 配套量化参数文件>
  --model <路径>
  --image_list <路径>
  --input_shape <input_name:n,c,h,w>
  --insert_op_conf <路径|none>（none 仅用于 QAT 无 AIPP 输入）
  --output <OM输出前缀>
  --soc_version <值>
  --compile_mode <值>
  --output_type <值>
  --quant_mode <值>
  --high_precision_layer <值>
  --online_model_type <值>
  --weight_quant_per_channel <0|1>
  --matmul_per_channel_enable <0|1>
  --all_batch_quant_together_enable <0|1>
  --softmax_optimize_enable <0|1>
  --dry-run
EOF
}

die() {
    printf '错误: %s\n' "$1" >&2
    exit 1
}

absolute_path() { realpath -m -- "$1"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --help|-h|--dry-run) ;;
        *) [[ $# -ge 2 && "$2" != --* ]] || die "$1 缺少参数值" ;;
    esac
    case "$1" in
        --quantization_method) QUANTIZATION_METHOD="$2"; shift 2 ;;
        --gfpq_param_file) GFPQ_PARAM_FILE="$2"; shift 2 ;;
        --model) MODEL_PATH="${2:-}"; shift 2 ;;
        --image_list) IMAGE_LIST_PATH="${2:-}"; shift 2 ;;
        --input_shape) INPUT_SHAPE="${2:-}"; shift 2 ;;
        --insert_op_conf) INSERT_OP_CONF="${2:-}"; shift 2 ;;
        --output) OUTPUT_PREFIX="${2:-}"; shift 2 ;;
        --soc_version) SOC_VERSION="${2:-}"; shift 2 ;;
        --compile_mode) COMPILE_MODE="${2:-}"; shift 2 ;;
        --output_type) OUTPUT_TYPE="${2:-}"; shift 2 ;;
        --quant_mode) QUANT_MODE="${2:-}"; shift 2 ;;
        --high_precision_layer) HIGH_PRECISION_LAYER="${2:-}"; shift 2 ;;
        --online_model_type) ONLINE_MODEL_TYPE="${2:-}"; shift 2 ;;
        --weight_quant_per_channel) WEIGHT_QUANT_PER_CHANNEL="${2:-}"; shift 2 ;;
        --matmul_per_channel_enable) MATMUL_PER_CHANNEL_ENABLE="${2:-}"; shift 2 ;;
        --all_batch_quant_together_enable) ALL_BATCH_QUANT_TOGETHER_ENABLE="${2:-}"; shift 2 ;;
        --softmax_optimize_enable) SOFTMAX_OPTIMIZE_ENABLE="${2:-}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        --help|-h) usage; exit 0 ;;
        *) die "未知参数：$1" ;;
    esac
done

[[ -n "${MODEL_PATH}" ]] || die "--model 不能为空"
[[ "$QUANTIZATION_METHOD" =~ ^(ptq|qat)$ ]] || die "--quantization_method 必须为 ptq 或 qat"
if [[ "$QUANTIZATION_METHOD" == ptq ]]; then
    [[ -n "$IMAGE_LIST_PATH" && -z "$GFPQ_PARAM_FILE" ]] || die "PTQ 需要 --image_list，不能设置 --gfpq_param_file"
else
    [[ -n "$GFPQ_PARAM_FILE" && -z "$IMAGE_LIST_PATH" ]] || die "QAT 需要 --gfpq_param_file，不使用 --image_list"
fi
[[ -n "${OUTPUT_PREFIX}" ]] || die "--output 不能为空"
[[ -n "${SOC_VERSION}" ]] || die "--soc_version 不能为空"
[[ -n "${COMPILE_MODE}" ]] || die "--compile_mode 不能为空"
[[ -n "${QUANT_MODE}" ]] || die "--quant_mode 不能为空"
[[ -n "${ONLINE_MODEL_TYPE}" ]] || die "--online_model_type 不能为空"
for value_name in \
    WEIGHT_QUANT_PER_CHANNEL \
    MATMUL_PER_CHANNEL_ENABLE \
    ALL_BATCH_QUANT_TOGETHER_ENABLE \
    SOFTMAX_OPTIMIZE_ENABLE; do
    [[ "${!value_name}" =~ ^[01]$ ]] || die "${value_name} 只能是 0 或 1"
done

MODEL_PATH="$(absolute_path "${MODEL_PATH}")"
[[ -z "$IMAGE_LIST_PATH" ]] || IMAGE_LIST_PATH="$(realpath -e -- "$IMAGE_LIST_PATH")"
[[ -z "$GFPQ_PARAM_FILE" ]] || GFPQ_PARAM_FILE="$(realpath -e -- "$GFPQ_PARAM_FILE")"
[[ "$INSERT_OP_CONF" == none ]] || INSERT_OP_CONF="$(realpath -e -- "$INSERT_OP_CONF")"
OUTPUT_PREFIX="$(absolute_path "${OUTPUT_PREFIX}")"

[[ -f "${MODEL_PATH}" ]] || die "ONNX模型不存在：${MODEL_PATH}"
[[ -z "$IMAGE_LIST_PATH" || -s "$IMAGE_LIST_PATH" ]] || die "量化图片列表为空或不存在"
[[ -z "$GFPQ_PARAM_FILE" || -s "$GFPQ_PARAM_FILE" ]] || die "QAT 量化参数文件为空或不存在"
[[ "$INSERT_OP_CONF" == none || -f "$INSERT_OP_CONF" ]] || die "AIPP 配置不存在"
[[ "$QUANTIZATION_METHOD" != ptq || "$INSERT_OP_CONF" != none ]] || die "图片 PTQ 需要 AIPP 配置"
# Preserve the original compile mode; b600 accepts 6 despite its abbreviated help.
[[ "$COMPILE_MODE" =~ ^(0|1|6)$ ]] || die "--compile_mode 必须为 0、1 或 6（默认）"
[[ "$MODEL_PATH$INSERT_OP_CONF$IMAGE_LIST_PATH$GFPQ_PARAM_FILE$SCRIPT_DIR" != *,* ]] || die "Docker 输入路径不能包含逗号"

ATC_COMMAND=(
    amct /helpers/convert.py
    --quantization_method="$QUANTIZATION_METHOD"
    --model="/inputs/$(basename "$MODEL_PATH")"
    --input_shape="${INPUT_SHAPE}"
    --output=/work/model
    --soc_version="${SOC_VERSION}"
    --online_model_type="${ONLINE_MODEL_TYPE}"
)

if [[ "$QUANTIZATION_METHOD" == ptq ]]; then
    ATC_COMMAND+=(
    --compile_mode="${COMPILE_MODE}"
    --quant_mode="${QUANT_MODE}"
    --weight_quant_per_channel="${WEIGHT_QUANT_PER_CHANNEL}"
    --matmul_per_channel_enable="${MATMUL_PER_CHANNEL_ENABLE}"
    --all_batch_quant_together_enable="${ALL_BATCH_QUANT_TOGETHER_ENABLE}"
    --softmax_optimize_enable="${SOFTMAX_OPTIMIZE_ENABLE}"
    )
fi

if [[ -n "${OUTPUT_TYPE}" ]]; then
    ATC_COMMAND+=(--output_type="${OUTPUT_TYPE}")
fi
if [[ "$QUANTIZATION_METHOD" == ptq && -n "${HIGH_PRECISION_LAYER}" ]]; then
    ATC_COMMAND+=(--high_precision_layer="${HIGH_PRECISION_LAYER}")
fi

EXTRA_MOUNTS=()
if [[ "$INSERT_OP_CONF" != none ]]; then
    EXTRA_MOUNTS+=(--mount "type=bind,src=$INSERT_OP_CONF,dst=/config/aipp.cfg,readonly")
    ATC_COMMAND+=(--insert_op_conf=/config/aipp.cfg)
fi
if [[ "$QUANTIZATION_METHOD" == ptq ]]; then
    CALIBRATION_ROOT="$(dirname "$IMAGE_LIST_PATH")"
    EXTRA_MOUNTS+=(--mount "type=bind,src=$CALIBRATION_ROOT,dst=/calibration,readonly")
    ATC_COMMAND+=(--image_list="/calibration/$(basename "$IMAGE_LIST_PATH")" --host_calibration_root="$CALIBRATION_ROOT")
else
    EXTRA_MOUNTS+=(--mount "type=bind,src=$GFPQ_PARAM_FILE,dst=/config/quant_param_record.txt,readonly")
    ATC_COMMAND+=(--gfpq_param_file=/config/quant_param_record.txt)
fi
printf '海思3403 SVP Docker 转换（%s）\n镜像: %s\n源模型: %s\n输出: %s.om\n' "$QUANTIZATION_METHOD" "$IMAGE" "$MODEL_PATH" "$OUTPUT_PREFIX"
printf '容器命令: '; printf '%q ' "${ATC_COMMAND[@]}"; printf '\n'

if [[ ${DRY_RUN} -eq 1 ]]; then
    printf 'dry-run完成，未生成OM文件。\n'
    exit 0
fi

printf '容器内存: 不设置 memory / memory-swap 上限\n'
command -v docker >/dev/null || die "未安装 Docker CLI"
# No implicit image download, device mounts, privileged mode, or host environment required.
docker image inspect "$IMAGE" --format '镜像ID: {{.Id}}' || die "本机镜像不可用或无权访问 Docker：$IMAGE"
WORK="$(mktemp -d /tmp/mlops-hisi3403-svp.XXXXXXXX)"
CONTAINER="mlops-hisi3403-svp-${WORK##*.}"
STAGED="" CLIENT_PID=""
cleanup() {
    local code=$?
    trap - EXIT INT TERM
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    if [[ -n "$CLIENT_PID" ]]; then wait "$CLIENT_PID" 2>/dev/null || true; fi
    [[ -z "$STAGED" ]] || rm -f -- "$STAGED"
    rm -rf -- "$WORK"
    exit "$code"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
printf '容器名称: %s\n' "$CONTAINER"
# Mount the source directory read-only so ONNX external data beside the model works.
docker create --name "$CONTAINER" --label mlops.converter=hisi3403-svp \
    --network none --init --user "$(id -u):$(id -g)" --env HOME=/work --workdir /work \
    --mount "type=bind,src=$(dirname "$MODEL_PATH"),dst=/inputs,readonly" \
    --mount "type=bind,src=$SCRIPT_DIR/convert.py,dst=/helpers/convert.py,readonly" \
    --mount "type=bind,src=$WORK,dst=/work" \
    --cpus=8 --shm-size=2g "${EXTRA_MOUNTS[@]}" "$IMAGE" "${ATC_COMMAND[@]}" >/dev/null
START_TIME=$SECONDS
docker start -a "$CONTAINER" &
CLIENT_PID=$!
if wait "$CLIENT_PID"; then CLIENT_CODE=0; else CLIENT_CODE=$?; fi
CLIENT_PID=""
OOM_KILLED="$(docker inspect --format '{{.State.OOMKilled}}' "$CONTAINER")"
[[ "$OOM_KILLED" != true ]] || die "容器发生 OOM；当前脚本未设置内存上限，请检查宿主机可用内存及上层 cgroup 限制"
(( CLIENT_CODE == 0 )) || die "Docker/ATC 执行失败，退出码 $CLIENT_CODE"
CONTAINER_CODE="$(docker inspect --format '{{.State.ExitCode}}' "$CONTAINER")"
[[ "$CONTAINER_CODE" == 0 ]] || die "ATC 执行失败，退出码 $CONTAINER_CODE"
[[ -s "$WORK/model.om" ]] || die "ATC返回成功，但未生成非空 OM 文件"
mkdir -p -- "$(dirname "$OUTPUT_PREFIX")"
STAGED="$(mktemp "$(dirname "$OUTPUT_PREFIX")/.svp-publish.XXXXXXXX")"
cp -- "$WORK/model.om" "$STAGED"
mv -f -- "$STAGED" "${OUTPUT_PREFIX}.om"
STAGED=""
printf 'ONNX转SVP OM成功：%s.om\n转换耗时：%s秒\n' "$OUTPUT_PREFIX" "$(( SECONDS - START_TIME ))"
