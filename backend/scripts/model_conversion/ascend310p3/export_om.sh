#!/usr/bin/env bash
# Offline floating-point ONNX compilation using the pinned 310P tools image.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGE="${ASCEND310P_DOCKER_IMAGE:-ascend310p-tools:cann9.2.1-amct0.24.1-r1}"
MODEL_PATH="" OUTPUT_PREFIX="" INPUT_SHAPE=""
SOC_VERSION=Ascend310P3 PRECISION=mixed_float16 OUTPUT_TYPE="" DRY_RUN=0
ENABLE_SINGLE_STREAM=true ENABLE_SMALL_CHANNEL=1
INSERT_OP_CONF=none
usage() {
    printf '%s\n' '用法: bash export_om.sh --model MODEL.onnx --input_shape images:1,3,H,W --output PREFIX' \
        '选项: --soc_version Ascend310P1|Ascend310P3 --precision_mode_v2 fp16|mixed_float16|origin' \
        '      --output_type FP32|FP16 --image IMAGE --dry-run' \
        '      --insert_op_conf PATH|none（原样使用配置文件，默认 none）' \
        '      --enable_single_stream true|false --enable_small_channel 0|1（默认启用）'
}
die() { printf '错误: %s\n' "$*" >&2; exit 1; }
while (( $# )); do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --dry-run) DRY_RUN=1; shift; continue ;;
        --model|--output|--input_shape|--soc_version|--precision_mode_v2|--output_type|--image|--enable_single_stream|--enable_small_channel|--insert_op_conf)
            (( $# >= 2 )) && [[ -n "$2" && "$2" != --* ]] || die "$1 缺少参数值" ;;
        *) die "未知参数: $1" ;;
    esac
    case "$1" in
        --model) MODEL_PATH="$2" ;;
        --output) OUTPUT_PREFIX="$2" ;;
        --input_shape) INPUT_SHAPE="$2" ;;
        --soc_version) SOC_VERSION="$2" ;;
        --precision_mode_v2) PRECISION="$2" ;;
        --output_type) OUTPUT_TYPE="$2" ;;
        --insert_op_conf) INSERT_OP_CONF="$2" ;;
        --image) IMAGE="$2" ;;
        --enable_single_stream) ENABLE_SINGLE_STREAM="$2" ;;
        --enable_small_channel) ENABLE_SMALL_CHANNEL="$2" ;;
    esac
    shift 2
done
[[ -n "$MODEL_PATH" && -n "$OUTPUT_PREFIX" ]] || die '--model 和 --output 必须填写'
[[ "$INPUT_SHAPE" =~ ^[^:,\;[:space:]]+:[1-9][0-9]*,[1-9][0-9]*,[1-9][0-9]*,[1-9][0-9]*$ ]] || die '请填写单输入 NCHW 静态 Shape'
[[ "$SOC_VERSION" =~ ^Ascend310P[13]$ ]] || die '不支持的 310P 芯片型号'
[[ "$PRECISION" == fp16 || "$PRECISION" == mixed_float16 || "$PRECISION" == origin ]] || die '精度必须为 fp16、mixed_float16 或 origin'
[[ -z "$OUTPUT_TYPE" || "$OUTPUT_TYPE" == FP32 || "$OUTPUT_TYPE" == FP16 ]] || die '不支持的输出类型'
[[ "$ENABLE_SINGLE_STREAM" =~ ^(true|false)$ ]] || die '--enable_single_stream 必须为 true 或 false'
[[ "$ENABLE_SMALL_CHANNEL" =~ ^[01]$ ]] || die '--enable_small_channel 必须为 0 或 1'
if [[ "$INSERT_OP_CONF" != none ]]; then
    [[ "$INPUT_SHAPE" =~ :1,3,[1-9][0-9]*,[1-9][0-9]*$ ]] || die 'AIPP 仅支持 batch=1、三通道输入'
    INSERT_OP_CONF="$(realpath -e -- "$INSERT_OP_CONF")"
    [[ -f "$INSERT_OP_CONF" && -s "$INSERT_OP_CONF" ]] || die "AIPP 配置不存在或为空: $INSERT_OP_CONF"
fi
MODEL_PATH="$(realpath -e -- "$MODEL_PATH")"
OUTPUT_PREFIX="$(realpath -m -- "$OUTPUT_PREFIX")"
[[ -f "$MODEL_PATH" && -s "$MODEL_PATH" ]] || die '模型不存在或为空'
[[ "$MODEL_PATH$SCRIPT_DIR$INSERT_OP_CONF" != *,* ]] || die 'Docker 挂载路径不能包含逗号'
AIPP_MOUNTS=()
if [[ "$INSERT_OP_CONF" != none ]]; then
    AIPP_MOUNTS=(--mount "type=bind,src=$INSERT_OP_CONF,dst=/config/$(basename "$INSERT_OP_CONF"),readonly")
    printf 'AIPP 配置文件（原样使用）: %s\n' "$INSERT_OP_CONF"
fi
ATC_COMMAND=(python3 /helpers/compile.py --model "/inputs/$(basename "$MODEL_PATH")"
    --input_shape "$INPUT_SHAPE" --soc_version "$SOC_VERSION"
    --precision_mode_v2 "$PRECISION" --output /work/model
    --enable_single_stream "$ENABLE_SINGLE_STREAM" --enable_small_channel "$ENABLE_SMALL_CHANNEL")
if [[ "$INSERT_OP_CONF" != none ]]; then ATC_COMMAND+=(--insert_op_conf "/config/$(basename "$INSERT_OP_CONF")"); fi
if [[ -n "$OUTPUT_TYPE" ]]; then ATC_COMMAND+=(--output_type "$OUTPUT_TYPE"); fi
printf 'ONNX → 昇腾 310P（Docker）\n镜像: %s\n源模型: %s\n输出: %s.om\n' "$IMAGE" "$MODEL_PATH" "$OUTPUT_PREFIX"
printf '源模型 SHA256: '; sha256sum -- "$MODEL_PATH"
printf '容器命令: '; printf '%q ' "${ATC_COMMAND[@]}"; printf '\n'
if (( DRY_RUN )); then
    printf 'dry-run完成，未启动容器，未生成OM文件。\n'
    exit 0
fi
command -v docker >/dev/null || die '未安装 Docker CLI'
docker image inspect "$IMAGE" --format '镜像ID: {{.Id}}' || die "本机镜像不可用或无权访问 Docker: $IMAGE"
WORK="$(mktemp -d /tmp/mlops-ascend310p.XXXXXXXX)"
CONTAINER="mlops-ascend310p-${WORK##*.}"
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
printf '容器名称: %s\n内存: 不设置容器内存上限\n' "$CONTAINER"
docker create --name "$CONTAINER" --label mlops.converter=ascend310p \
    --network none --init --user "$(id -u):$(id -g)" --env HOME=/work --workdir /work \
    --mount "type=bind,src=$(dirname "$MODEL_PATH"),dst=/inputs,readonly" \
    --mount "type=bind,src=$SCRIPT_DIR/compile.py,dst=/helpers/compile.py,readonly" \
    --mount "type=bind,src=$WORK,dst=/work" \
    "${AIPP_MOUNTS[@]}" "$IMAGE" "${ATC_COMMAND[@]}" >/dev/null
START_TIME=$SECONDS
docker start -a "$CONTAINER" &
CLIENT_PID=$!
if wait "$CLIENT_PID"; then CLIENT_CODE=0; else CLIENT_CODE=$?; fi
CLIENT_PID=""
OOM_KILLED="$(docker inspect --format '{{.State.OOMKilled}}' "$CONTAINER")"
[[ "$OOM_KILLED" != true ]] || die '容器发生 OOM，请检查宿主机可用内存和上层限制'
(( CLIENT_CODE == 0 )) || die "Docker/ATC 执行失败，退出码 $CLIENT_CODE"
CONTAINER_CODE="$(docker inspect --format '{{.State.ExitCode}}' "$CONTAINER")"
[[ "$CONTAINER_CODE" == 0 ]] || die "ATC 执行失败，退出码 $CONTAINER_CODE"
[[ -s "$WORK/model.om" ]] || die 'ATC 未生成非空 OM 文件'
mkdir -p -- "$(dirname "$OUTPUT_PREFIX")"
STAGED="$(mktemp "$(dirname "$OUTPUT_PREFIX")/.310p-publish.XXXXXXXX")"
cp -- "$WORK/model.om" "$STAGED"
mv -f -- "$STAGED" "${OUTPUT_PREFIX}.om"
STAGED=""
printf '310P OM转换成功: %s.om\n转换耗时: %s秒\n' "$OUTPUT_PREFIX" "$(( SECONDS - START_TIME ))"
