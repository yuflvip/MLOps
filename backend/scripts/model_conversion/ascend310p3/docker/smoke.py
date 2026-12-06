"""Synthetic CPU PTQ and deploy ONNX -> Ascend310P3 OM, without device mounts."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper
import onnxruntime as ort
from versions import versions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = {'versions': versions(), 'scope': 'Synthetic conversion smoke test; no board or business accuracy validation'}
    rng = np.random.default_rng(7)
    initializers = [numpy_helper.from_array(rng.normal(0, 0.1, (4, 3, 3, 3)).astype(np.float32), 'weight'),
                    numpy_helper.from_array(np.zeros(4, dtype=np.float32), 'bias')]
    nodes = [helper.make_node('Conv', ['images', 'weight', 'bias'], ['conv'], name='conv', kernel_shape=[3, 3]),
             helper.make_node('Relu', ['conv'], ['relu'], name='relu'),
             helper.make_node('GlobalAveragePool', ['relu'], ['output'], name='pool')]
    graph = helper.make_graph(nodes, 'amct_smoke',
        [helper.make_tensor_value_info('images', TensorProto.FLOAT, [1, 3, 16, 16])],
        [helper.make_tensor_value_info('output', TensorProto.FLOAT, [1, 4, 1, 1])], initializers)
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid('', 11)])
    model.ir_version = 7
    onnx.checker.check_model(model)
    source = output / 'model.onnx'; onnx.save(model, source)
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    calibration = output / 'calibration'; calibration.mkdir()
    for index in range(4):
        rng.normal(size=(1, 3, 16, 16)).astype(np.float32).tofile(calibration / ('%03d.bin' % index))
    quantized = output / 'quantized'; quantized.mkdir()
    command = ['amct_onnx', 'calibration', '--model', str(source), '--input_shape', 'images:1,3,16,16',
               '--data_types', 'float32', '--data_dir', str(calibration), '--batch_num', '4',
               '--save_path', str(quantized / 'model')]
    with (output / 'amct.log').open('w') as log:
        subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
    deploy = quantized / 'model_deploy_model.onnx'
    assert deploy.is_file() and deploy.stat().st_size > 0
    fake = quantized / 'model_fake_quant_model.onnx'
    if fake.is_file():
        import amct_onnx
        library = Path(amct_onnx.__file__).parent / 'custom_op/libamct_onnx_ops.so'
        options = ort.SessionOptions(); options.register_custom_ops_library(str(library))
        session = ort.InferenceSession(str(fake), options, providers=['CPUExecutionProvider'])
        result = session.run(None, {'images': rng.normal(size=(1, 3, 16, 16)).astype(np.float32)})
        assert all(np.isfinite(item).all() for item in result)
        report['fake_quant_finite'] = True
    command = ['atc', '--framework=5', '--model=' + str(deploy), '--input_format=NCHW',
               '--input_shape=images:1,3,16,16', '--soc_version=Ascend310P3',
               '--output=' + str(output / 'model_int8')]
    with (output / 'atc.log').open('w') as log:
        subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
    om = output / 'model_int8.om'
    assert om.is_file() and om.stat().st_size > 0
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_sha
    report.update(amct='passed', atc='passed', source_unchanged=True,
                  calibration_batches=4, om_bytes=om.stat().st_size,
                  om_sha256=hashlib.sha256(om.read_bytes()).hexdigest())
    (output / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2), flush=True)


if __name__ == '__main__':
    main()
