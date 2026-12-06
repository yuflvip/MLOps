"""Validate a floating-point single-input ONNX and run the 310P ATC in Docker."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess



def validate_aipp_config(source, height, width):
    """Check the selected static config without generating or rewriting a file."""
    text = Path(source).read_text(encoding='utf-8')
    requires_size = bool(re.search(r'(?m)^[ \t]*(?:crop|padding)[ \t]*:[ \t]*true\b', text))
    for key, expected in [('src_image_size_w', width), ('src_image_size_h', height)]:
        values = re.findall(r'(?m)^[ \t]*' + key + r'[ \t]*:[ \t]*([^#\r\n]*)(?:#.*)?$', text)
        if not values and not requires_size:
            continue
        if len(values) != 1 or not re.fullmatch(r'[0-9]+', values[0].strip()):
            raise ValueError('AIPP 配置 ' + str(source) + ' 的 ' + key + ' 须为非负整数；开启 crop/padding 时必须显式填写正尺寸')
        value = int(values[0])
        if value == 0 and requires_size:
            raise ValueError('AIPP 配置开启 crop/padding 时，' + key + ' 不能为 0')
        if value not in (0, expected):
            raise ValueError('AIPP 配置 ' + str(source) + ' 的 ' + key + ' 必须与输入 Shape 一致（' + str(expected) + '），请修改或选择正确的配置文件；不会自动改写')
    return text


def main():
    import onnx
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--input_shape', required=True)
    parser.add_argument('--soc_version', choices=('Ascend310P1', 'Ascend310P3'), required=True)
    parser.add_argument('--precision_mode_v2', choices=('fp16', 'mixed_float16', 'origin'), required=True)
    parser.add_argument('--enable_single_stream', choices=('true', 'false'), default='true')
    parser.add_argument('--enable_small_channel', choices=('0', '1'), default='1')
    parser.add_argument('--insert_op_conf', type=Path)
    parser.add_argument('--output', required=True)
    parser.add_argument('--output_type', choices=('FP16', 'FP32'))
    args = parser.parse_args()
    model = onnx.load(str(args.model), load_external_data=False)
    opsets = [(item.domain, item.version) for item in model.opset_import]
    print('ONNX Opset: ' + repr(opsets), flush=True)
    initializers = {item.name for item in model.graph.initializer}
    inputs = [item for item in model.graph.input if item.name not in initializers]
    match = re.fullmatch(r'([^:,;\s]+):([1-9]\d*,[1-9]\d*,[1-9]\d*,[1-9]\d*)', args.input_shape)
    if len(inputs) != 1 or not match or inputs[0].name != match.group(1):
        raise ValueError('仅支持单输入 NCHW，输入名必须与 ONNX 一致')
    tensor = inputs[0].type.tensor_type
    if tensor.elem_type not in (onnx.TensorProto.FLOAT, onnx.TensorProto.FLOAT16):
        raise ValueError('首版仅支持 FP32 / FP16 模型输入')
    requested = [int(value) for value in match.group(2).split(',')]
    if len(tensor.shape.dim) != 4 or any(dim.HasField('dim_value') and dim.dim_value > 0 and dim.dim_value != value
                                       for dim, value in zip(tensor.shape.dim, requested)):
        raise ValueError('输入维度与 ONNX 不匹配')
    # ATC may read external weights. Validate all references before invoking it.
    from onnx.external_data_helper import _get_all_tensors
    for item in _get_all_tensors(model):
        if item.data_location == onnx.TensorProto.EXTERNAL:
            location = dict((entry.key, entry.value) for entry in item.external_data).get('location', '')
            external = (args.model.parent / location).resolve()
            if not location or not external.is_relative_to(args.model.parent.resolve()) or not external.is_file():
                raise ValueError('ONNX 外部权重不存在或超出挂载目录')
    command = ['atc', '--framework=5', '--model=' + str(args.model), '--input_format=NCHW',
               '--input_shape=' + args.input_shape, '--soc_version=' + args.soc_version,
               '--precision_mode_v2=' + args.precision_mode_v2, '--output=' + args.output,
               '--enable_single_stream=' + args.enable_single_stream,
               '--enable_small_channel=' + args.enable_small_channel]
    if args.insert_op_conf:
        if requested[:2] != [1, 3]:
            raise ValueError('当前 AIPP 仅支持 batch=1、三通道输入')
        text = validate_aipp_config(args.insert_op_conf, requested[2], requested[3])
        command.append('--insert_op_conf=' + str(args.insert_op_conf))
        print('AIPP 配置文件（原样使用）: ' + str(args.insert_op_conf), flush=True)
        print('AIPP SHA256: ' + hashlib.sha256(args.insert_op_conf.read_bytes()).hexdigest(), flush=True)
        print(text, flush=True)
    if args.output_type:
        command.append('--output_type=' + args.output_type)
    print('实际 ATC 命令: ' + repr(command), flush=True)
    print('源模型 SHA256: ' + hashlib.sha256(args.model.read_bytes()).hexdigest(), flush=True)
    result = subprocess.run(command)
    if result.returncode and any(domain in ('', 'ai.onnx') and version >= 20 for domain, version in opsets):
        print('提示: 若上方日志包含 No operator plugin is registered 或 Not_Supported_Operator，请检查 ONNX Opset 兼容性；当前 310P 环境已验证 Opset 17。请从原权重重新导出 Opset 17，不要只修改 ONNX 的版本号。', flush=True)
    if result.returncode == -9:
        print('ATC 被 SIGKILL 终止，请检查 OOM 和系统记录', flush=True)
    raise SystemExit(result.returncode if result.returncode >= 0 else 128 - result.returncode)


if __name__ == '__main__':
    main()
