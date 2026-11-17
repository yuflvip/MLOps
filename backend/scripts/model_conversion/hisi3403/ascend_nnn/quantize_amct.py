"""HGNET PTQ profile reproduced from the validated twowheel B5 workflow."""
import argparse
import faulthandler
import json
import os
from pathlib import Path


def float_layers(model):
    layers = [node.name for node in model.graph.node if node.op_type == 'Gemm'
              or (node.op_type == 'Conv' and node.name.startswith('/stem/'))]
    if len(layers) != 6 or len(set(layers)) != 6:
        raise ValueError('HGNET PTQ expects five /stem/ Conv layers and one Gemm layer')
    if sum(node.op_type == 'Gemm' for node in model.graph.node) != 1:
        raise ValueError('HGNET PTQ expects one Gemm layer')
    return layers


def main():
    faulthandler.enable()
    for key in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ[key] = '4'
    import numpy as np
    import onnx
    import onnxruntime as ort
    import amct_onnx as amct

    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('model', 'calibration', 'output'):
        parser.add_argument('--' + key, required=True)
    args = parser.parse_args()
    files = sorted(Path(args.calibration).glob('*.npz'))
    if not files:
        parser.error('No calibration batches found')
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=False)
    model = onnx.load(args.model)
    skip = float_layers(model)
    del model
    print(json.dumps({'ptq_profile': 'hgnet_stem_gemm_float', 'float_layers': skip,
                      'calibration_count': len(files), 'ort_intra_threads': 4,
                      'ort_inter_threads': 1, 'native_threads': 4}), flush=True)
    config = str(out / 'quant_config.json')
    modified = str(out / 'modified.onnx')
    record = str(out / 'record.txt')
    amct.create_quant_config(config_file=config, model_file=args.model,
                             skip_layers=skip, batch_num=len(files))
    amct.quantize_model(config_file=config, model_file=args.model,
                       modified_onnx_file=modified, record_file=record)
    options = amct.AMCT_SO
    if isinstance(options, str):
        options = ort.SessionOptions()
        options.register_custom_ops_library(amct.AMCT_SO)
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    session = ort.InferenceSession(modified, options, providers=['CPUExecutionProvider'])
    specs = session.get_inputs()
    if len(specs) != 1:
        raise ValueError('HGNET PTQ expects one input')
    for index, path in enumerate(files, 1):
        with np.load(path, allow_pickle=False) as batch:
            if batch.files != [specs[0].name]:
                raise ValueError('Calibration input name mismatch: ' + str(path))
            data = batch[specs[0].name]
            if data.dtype != np.float32 or not np.isfinite(data).all():
                raise ValueError('Invalid calibration tensor: ' + str(path))
            session.run(None, {specs[0].name: data})
        print('Calibration %d/%d' % (index, len(files)), flush=True)
    amct.save_model(modified_onnx_file=modified, record_file=record,
                    save_path=str(out / 'model'))
    if not (out / 'model_deploy_model.onnx').is_file():
        raise RuntimeError('AMCT did not generate deploy model')
    print('AMCT deploy model: ' + str(out / 'model_deploy_model.onnx'), flush=True)


if __name__ == '__main__':
    main()
