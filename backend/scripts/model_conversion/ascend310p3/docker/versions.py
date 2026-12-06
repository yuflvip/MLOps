"""Inspect AMCT runtime and load its real ORT custom-op library."""
import hashlib
import importlib.metadata
import json
from pathlib import Path

import amct_onnx
import numpy
import onnx
import onnxruntime


def versions():
    library = Path(amct_onnx.__file__).parent / 'custom_op/libamct_onnx_ops.so'
    if not library.is_file():
        raise RuntimeError('AMCT custom-op library is missing')
    options = onnxruntime.SessionOptions()
    options.register_custom_ops_library(str(library))
    report = {
        'amct_onnx': importlib.metadata.version('amct_onnx'),
        'onnx': onnx.__version__, 'onnxruntime': onnxruntime.__version__,
        'numpy': numpy.__version__,
        'protobuf': importlib.metadata.version('protobuf'),
        'custom_op_sha256': hashlib.sha256(library.read_bytes()).hexdigest(),
        'custom_op_load': 'passed',
    }
    assert report['amct_onnx'] == '0.24.1'
    assert report['onnx'] == '1.18.0'
    assert report['onnxruntime'] == '1.20.0'
    return report


if __name__ == '__main__':
    print(json.dumps(versions(), indent=2))
