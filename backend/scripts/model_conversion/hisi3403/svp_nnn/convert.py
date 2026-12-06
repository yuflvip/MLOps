"""Run inside the SVP image: validate ONNX inputs and map calibration paths."""
import argparse
from pathlib import Path
import re
import subprocess


def calibration_list(source, host_root, target, container_root=Path('/calibration')):
    root = container_root.resolve()
    images = []
    for line in source.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        path = Path(line.strip())
        relative = path.relative_to(host_root) if path.is_absolute() else path
        mapped = (root / relative).resolve()
        # Python 3.7 has no Path.is_relative_to.
        mapped.relative_to(root)
        if not mapped.is_file():
            raise ValueError('校准图片不存在: ' + str(mapped))
        if any(c.isspace() for c in str(mapped)):
            raise ValueError('SVP 图片列表不支持包含空白的图片路径: ' + str(mapped))
        images.append(str(mapped))
    if not images:
        raise ValueError('校准图片列表为空')
    target.write_text('\n'.join(images) + '\n', encoding='utf-8')
    return len(images)


def input_shape(model, requested):
    import onnx
    graph = onnx.load(str(model), load_external_data=False).graph
    initializers = {i.name for i in graph.initializer}
    inputs = [i for i in graph.input if i.name not in initializers]
    if len(inputs) != 1:
        raise ValueError('当前 SVP 图片转换仅支持单输入 ONNX')
    tensor = inputs[0]
    dims = [d.dim_value if d.HasField('dim_value') else None
            for d in tensor.type.tensor_type.shape.dim]
    if requested:
        match = re.fullmatch(r'([^:,;\s]+):([1-9]\d*,[1-9]\d*,[1-9]\d*,[1-9]\d*)', requested)
        if not match or match.group(1) != tensor.name:
            raise ValueError('input_shape 的输入名或格式与 ONNX 不匹配')
        actual = [int(n) for n in match.group(2).split(',')]
        if len(dims) != 4 or any(n and n != v for n, v in zip(dims, actual)):
            raise ValueError('input_shape 与 ONNX 静态维度不匹配')
    else:
        if len(dims) != 4 or any(not d or d < 1 for d in dims):
            raise ValueError('请为动态或非四维输入提供具体 input_shape')
        requested = tensor.name + ':' + ','.join(str(d) for d in dims)
    return tensor.name, requested


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True, type=Path)
    parser.add_argument('--input_shape', default='')
    parser.add_argument('--output', required=True)
    parser.add_argument('--quantization_method', choices=('ptq', 'qat'), required=True)
    parser.add_argument('--image_list', type=Path)
    parser.add_argument('--host_calibration_root', type=Path)
    parser.add_argument('--gfpq_param_file', type=Path)
    parser.add_argument('--insert_op_conf')
    args, options = parser.parse_known_args()
    name, shape = input_shape(args.model, args.input_shape)
    command = ['/usr/local/bin/svp-tool', 'atc', '--framework=5',
               '--model=' + str(args.model), '--input_shape=' + shape,
               '--input_format=NCHW', '--output=' + args.output] + options
    if args.insert_op_conf:
        command.append('--insert_op_conf=' + args.insert_op_conf)
    if args.quantization_method == 'ptq':
        if not args.image_list or not args.host_calibration_root or not args.insert_op_conf:
            raise ValueError('图片 PTQ 需要图片列表和 AIPP 配置')
        target = Path('/work/calibration.txt')
        count = calibration_list(args.image_list, args.host_calibration_root, target)
        command += ['--image_list=' + name + ':' + str(target)]
        print('PTQ 校准图片: %d；使用 AIPP 预处理' % count, flush=True)
    else:
        if not args.gfpq_param_file or not args.gfpq_param_file.is_file():
            raise ValueError('QAT 需要 SVP AMCT 配套 quant_param_record.txt')
        record = args.gfpq_param_file.read_text(encoding='utf-8')
        if not re.search(r'\blayer\s*\{', record) or not re.search(r'\bquant_param\s*\{', record):
            raise ValueError('不是 SVP AMCT 量化参数文件')
        command += ['--gfpq_param_file=' + str(args.gfpq_param_file)]
        print('QAT: 使用已有量化参数，不执行重新校准或训练', flush=True)
    print('ATC 参数: ' + repr(command), flush=True)
    result = subprocess.run(command)
    if result.returncode == -9:
        print('错误: ATC 被 SIGKILL 强制终止；请检查容器 OOM 状态和系统内存记录。', flush=True)
        raise SystemExit(137)
    if result.returncode:
        raise SystemExit(result.returncode if result.returncode > 0 else 128 - result.returncode)


if __name__ == '__main__':
    main()
