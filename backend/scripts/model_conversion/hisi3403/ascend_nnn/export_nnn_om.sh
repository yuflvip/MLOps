#!/usr/bin/env bash
# Host wrapper: the image's hisi-tool entrypoint initializes the ATC environment.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="${HISI3403_DOCKER_IMAGE:-hisi3403-tools:ubuntu18-20261025-r1}"
MODEL_PATH="" INPUT_SHAPE="" OUTPUT_PREFIX=""
INSERT_OP_CONF="${SCRIPT_DIR}/configs/insert_op_nnn_hgnet.cfg"
SOC_VERSION="OPTG" ENABLE_SINGLE_STREAM="true" ENABLE_SMALL_CHANNEL="1"
DRY_RUN=0
QUANTIZE=false DATASET_DIR="" MAX_SAMPLES=0
usage() {
    cat <<'EOF'
用法：bash export_nnn_om.sh --model model.onnx --input_shape images:1,3,224,224 --output output/best [参数]
参数：--insert_op_conf PATH --soc_version OPTG --enable_single_stream true|false
      --enable_small_channel 0|1 --dry-run
      --quantize true|false --dataset-dir 图片目录 --max-samples 0（默认使用全部图片）
使用本机 Docker 镜像；HISI3403_DOCKER_IMAGE 可覆盖默认镜像。不依赖宿主机 conda。
EOF
}
die() { printf '错误: %s\n' "$*" >&2; exit 1; }
while (( $# )); do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --dry-run) DRY_RUN=1; shift; continue ;;
        --quantize|--dataset-dir|--max-samples|--model|--input_shape|--insert_op_conf|--output|--soc_version|--enable_single_stream|--enable_small_channel)
            (( $# >= 2 )) && [[ -n "$2" && "$2" != --* ]] || die "$1 缺少参数值" ;;
        *) die "未知参数：$1" ;;
    esac
    case "$1" in
        --quantize) QUANTIZE="$2" ;;
        --dataset-dir) DATASET_DIR="$2" ;;
        --max-samples) MAX_SAMPLES="$2" ;;
        --model) MODEL_PATH="$2" ;;
        --input_shape) INPUT_SHAPE="$2" ;;
        --insert_op_conf) INSERT_OP_CONF="$2" ;;
        --output) OUTPUT_PREFIX="$2" ;;
        --soc_version) SOC_VERSION="$2" ;;
        --enable_single_stream) ENABLE_SINGLE_STREAM="$2" ;;
        --enable_small_channel) ENABLE_SMALL_CHANNEL="$2" ;;
    esac
    shift 2
done
[[ -n "$MODEL_PATH" && -n "$OUTPUT_PREFIX" ]] || die "--model 和 --output 不能为空"
[[ "$INPUT_SHAPE" == *:* ]] || die "--input_shape 格式应为 input_name:n,c,h,w"
[[ "$ENABLE_SINGLE_STREAM" =~ ^(true|false)$ ]] || die "--enable_single_stream 只能是 true 或 false"
[[ "$ENABLE_SMALL_CHANNEL" =~ ^[01]$ ]] || die "--enable_small_channel 只能是 0 或 1"
MODEL_PATH="$(realpath -m -- "$MODEL_PATH")"
INSERT_OP_CONF="$(realpath -m -- "$INSERT_OP_CONF")"
OUTPUT_PREFIX="$(realpath -m -- "$OUTPUT_PREFIX")"
[[ -f "$MODEL_PATH" ]] || die "ONNX模型不存在：$MODEL_PATH"
[[ -f "$INSERT_OP_CONF" ]] || die "AIPP配置不存在：$INSERT_OP_CONF"
# Docker --mount uses comma-separated fields; reject rather than silently mis-mount.
[[ "$MODEL_PATH$INSERT_OP_CONF" != *,* ]] || die "输入路径不能包含逗号"
[[ "$QUANTIZE" =~ ^(true|false)$ ]] || die "--quantize 必须为 true 或 false"
[[ "$MAX_SAMPLES" =~ ^(0|[1-9][0-9]*)$ ]] && (( MAX_SAMPLES <= 10000 )) || die "--max-samples 必须为 0 到 10000（0 表示全部图片）"
EXTRA_MOUNTS=()
QUANT_RUNTIME=()
if [[ "$QUANTIZE" == true ]]; then
    [[ -n "$DATASET_DIR" && -d "$DATASET_DIR" ]] || die "量化需要 --dataset-dir 图片目录"
    DATASET_DIR="$(realpath -- "$DATASET_DIR")"
    [[ "$DATASET_DIR$SCRIPT_DIR" != *,* ]] || die "量化路径不能包含逗号"
    [[ -f "$SCRIPT_DIR/prepare_calibration.py" ]] || die "缺少校准图片预处理脚本"
    [[ -f "$SCRIPT_DIR/quantize_amct.py" && -f "$SCRIPT_DIR/configs/hgnet_int8_ub_off.cfg" ]] || die "缺少 HGNET PTQ 脚本或融合配置"
    QUANT_RUNTIME=(--cpus=8 --memory=48g --memory-swap=48g --shm-size=2g)
    EXTRA_MOUNTS=(--mount "type=bind,src=$DATASET_DIR,dst=/calibration,readonly"
        --mount "type=bind,src=$SCRIPT_DIR/prepare_calibration.py,dst=/helpers/prepare_calibration.py,readonly"
        --mount "type=bind,src=$SCRIPT_DIR/quantize_amct.py,dst=/helpers/quantize_amct.py,readonly"
        --mount "type=bind,src=$SCRIPT_DIR/configs/hgnet_int8_ub_off.cfg,dst=/config/quant_fusion.cfg,readonly")
fi
ATC_COMMAND=(atc --framework=5 "--model=/inputs/$(basename "$MODEL_PATH")"
    "--input_shape=$INPUT_SHAPE" --insert_op_conf=/config/aipp.cfg --output=/work/model
    "--enable_single_stream=$ENABLE_SINGLE_STREAM" "--enable_small_channel=$ENABLE_SMALL_CHANNEL"
    "--soc_version=$SOC_VERSION")
printf 'ONNX转海思3403昇腾NNN（Docker）\n镜像: %s\n源模型: %s\nAIPP配置: %s\n输出: %s.om\n' "$IMAGE" "$MODEL_PATH" "$INSERT_OP_CONF" "$OUTPUT_PREFIX"
printf '容器ATC命令: '; printf '%q ' "${ATC_COMMAND[@]}"; printf '\n'
CONTAINER_COMMAND=("${ATC_COMMAND[@]}")
if [[ "$QUANTIZE" == true ]]; then
    printf '量化: INT8 (AMCT)；校准目录: %s；图片上限: %s（0 表示全部）\n' "$DATASET_DIR" "$MAX_SAMPLES"
    # Positional arguments keep model paths and shapes out of shell code.
    PIPELINE='
set -euo pipefail
model=$1; shape=$2; samples=$3; shift 3
/usr/local/bin/hisi-tool amct /helpers/prepare_calibration.py --model "$model" --input-shape "$shape" --dataset-dir /calibration --aipp /config/aipp.cfg --output /work/calibration --max-samples "$samples"
/usr/local/bin/hisi-tool amct /helpers/quantize_amct.py --model "$model" --calibration /work/calibration --output /work/quantized
exec /usr/local/bin/hisi-tool atc --framework=5 --fusion_switch_file=/config/quant_fusion.cfg --model=/work/quantized/model_deploy_model.onnx --input_shape="$shape" --insert_op_conf=/config/aipp.cfg --output=/work/model "$@"
'
    CONTAINER_COMMAND=(shell -c "$PIPELINE" nnn-quantize "/inputs/$(basename "$MODEL_PATH")" "$INPUT_SHAPE" "$MAX_SAMPLES"
        "--enable_single_stream=$ENABLE_SINGLE_STREAM" "--enable_small_channel=$ENABLE_SMALL_CHANNEL" "--soc_version=$SOC_VERSION")
    printf '量化流程: 图片预处理 -> AMCT 校准（stem/Gemm 保持浮点） -> deploy ONNX -> ATC OM（UBFusion 关闭）\n'
fi
if (( DRY_RUN )); then
    printf 'dry-run完成，未启动容器，未生成OM文件。\n'
    exit 0
fi
command -v docker >/dev/null || die "未安装 Docker CLI"
# No implicit image download, device mounts, privileged mode, or host environment required.
docker image inspect "$IMAGE" --format '镜像ID: {{.Id}}' || die "本机镜像不可用或无权访问 Docker：$IMAGE"
WORK="$(mktemp -d /tmp/mlops-hisi3403-nnn.XXXXXXXX)"
CONTAINER="mlops-hisi3403-nnn-${WORK##*.}"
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
docker create --name "$CONTAINER" --label mlops.converter=hisi3403-ascend-nnn \
    --network none --init --user "$(id -u):$(id -g)" --env HOME=/work --workdir /work \
    --mount "type=bind,src=$(dirname "$MODEL_PATH"),dst=/inputs,readonly" \
    --mount "type=bind,src=$INSERT_OP_CONF,dst=/config/aipp.cfg,readonly" \
    --mount "type=bind,src=$WORK,dst=/work" \
    "${QUANT_RUNTIME[@]}" "${EXTRA_MOUNTS[@]}" "$IMAGE" "${CONTAINER_COMMAND[@]}" >/dev/null
START_TIME=$SECONDS
docker start -a "$CONTAINER" &
CLIENT_PID=$!
if wait "$CLIENT_PID"; then CLIENT_CODE=0; else CLIENT_CODE=$?; fi
CLIENT_PID=""
(( CLIENT_CODE == 0 )) || die "Docker/ATC 执行失败，退出码 $CLIENT_CODE"
CONTAINER_CODE="$(docker inspect --format '{{.State.ExitCode}}' "$CONTAINER")"
[[ "$CONTAINER_CODE" == 0 ]] || die "ATC 执行失败，退出码 $CONTAINER_CODE"
[[ -s "$WORK/model.om" ]] || die "ATC返回成功，但未生成非空 OM 文件"
mkdir -p -- "$(dirname "$OUTPUT_PREFIX")"
STAGED="$(mktemp "$(dirname "$OUTPUT_PREFIX")/.nnn-publish.XXXXXXXX")"
cp -- "$WORK/model.om" "$STAGED"
mv -f -- "$STAGED" "${OUTPUT_PREFIX}.om"
STAGED=""
printf 'ONNX转昇腾NNN OM成功：%s.om\n转换耗时：%s秒\n' "$OUTPUT_PREFIX" "$(( SECONDS - START_TIME ))"
