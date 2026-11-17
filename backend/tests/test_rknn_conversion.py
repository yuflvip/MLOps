import asyncio
import importlib.util
import json
from pathlib import Path
import sys

import pytest
from sqlalchemy.orm import sessionmaker

from app.domain.common.exceptions import ExpConflictError, ExpValidationError
from app.infrastructure.config.settings import ModelConverterRuntimeSettings
from app.infrastructure.db.models import ModelConversionModel, QuantizationDatasetModel
from app.infrastructure.model_conversion import LocalModelConversionScheduler
from tests.test_model_conversion_service import build_service


SCRIPT = Path(__file__).parents[1] / "scripts/model_conversion/rknn/export_rknn.py"


@pytest.fixture
def setup_conversion(tmp_path):
    session, service, queue, exp, root = build_service(tmp_path)
    (root / "best.onnx").write_bytes(b"source")
    service._settings.converters["onnx_to_rk3588"] = ModelConverterRuntimeSettings(
        enabled=True, python_path=sys.executable, working_dir=str(tmp_path),
        script_path=str(tmp_path / "compiler.py"))
    service._quantization_storage_root = tmp_path / "datasets"
    images = service._quantization_storage_root / "vehicle" / "images"
    images.mkdir(parents=True)
    # Deliberately no old ref_img_list.txt: RKNN builds its own list from current images.
    dataset = QuantizationDatasetModel(name="vehicle", storage_path=str(images.parent), image_count=1, size_bytes=1)
    session.add(dataset)
    session.commit()
    yield session, service, queue, exp, root, dataset
    session.close()


def create(setup, params=None):
    _, service, _, exp, _, _ = setup
    return service.create_conversion(exp.id, converter_code="onnx_to_rk3588",
                                     source_file="best.onnx", output_file="best_3588.rknn",
                                     params=params or {})


@pytest.mark.parametrize("precision", ["int8", "hybrid"])
def test_fp16_and_int8_dataset_resolution(setup_conversion, precision):
    session, service, queue, exp, root, dataset = setup_conversion
    item = create(setup_conversion)
    assert item["target_platform"] == "rk3588"
    assert "dataset_dir" not in item["params"]
    assert queue.submitted == [item["id"]]
    result = service._validate_rknn_params({"precision": precision, "quantization_dataset_id": dataset.id})
    assert result["dataset_dir"] == str(Path(dataset.storage_path) / "images")
    dataset.storage_path = str(root)
    (root / "images").mkdir()
    with pytest.raises(ExpValidationError, match="存储根目录"):
        service._validate_rknn_params({"precision": precision, "quantization_dataset_id": dataset.id})


@pytest.mark.parametrize("params", [
    {"precision": "int8"}, {"precision": "hybrid"}, {"precision": "int4"}, {"std": [1, 0, 1]},
    {"mean": [0, float("nan"), 0]}, {"mean": [True, 0, 0]}, {"mean": "0,0,0"},
    {"input_shape": "images:2,3,640,640"}, {"max_samples": True}, {"max_samples": -1},
    {"overwrite": "false"}, {"dataset_dir": "/tmp"}, {"color_order": "rgba"}, {"profile": "yolo26"},
])
def test_invalid_parameters(setup_conversion, params):
    with pytest.raises(ExpValidationError):
        create(setup_conversion, params)


def test_output_conflict(setup_conversion):
    root = setup_conversion[4]
    (root / "best_3588.rknn").write_bytes(b"old")
    with pytest.raises(ExpConflictError):
        create(setup_conversion)


def test_relocated_dataset_uses_configured_root(setup_conversion):
    _, service, _, _, _, dataset = setup_conversion
    dataset.storage_path = "/old/workspace/datasets/vehicle"
    result = service._validate_rknn_params({"precision": "int8", "quantization_dataset_id": dataset.id})
    assert result["dataset_dir"] == str(service._quantization_storage_root / "vehicle/images")


@pytest.mark.parametrize("precision", ["int8", "hybrid"])
@pytest.mark.parametrize("outcome", ["success", "empty", "missing", "failed"])
def test_scheduler_publication_and_isolation(setup_conversion, tmp_path, outcome, precision):
    session, service, _, _, root, dataset = setup_conversion
    out = root / "best_3588.rknn"
    out.write_bytes(b"previous")
    script = Path(service._settings.converters["onnx_to_rk3588"].script_path)
    script.write_text('''import argparse, pathlib, sys
p = argparse.ArgumentParser()
for key in ('onnx', 'output', 'target-platform', 'precision', 'profile', 'color-order', 'resize-mode', 'max-samples', 'mean', 'std', 'dataset-dir'):
    p.add_argument('--' + key)
a = p.parse_args()
assert a.precision == PRECISION
assert a.profile == 'yolov8'
assert a.mean == '-1,2,3'
assert a.std == '255,255,255'
assert pathlib.Path(a.onnx).read_bytes() == b'source'
assert pathlib.Path(a.dataset_dir).is_dir()
'''.replace('PRECISION', repr(precision)) + f"assert pathlib.Path.cwd() != pathlib.Path({str(root)!r})\n" + f'''
pathlib.Path({str(tmp_path / 'cwd')!r}).write_text(str(pathlib.Path.cwd()))
if {outcome!r} != 'missing':
    pathlib.Path(a.output).write_bytes(b'' if {outcome!r} == 'empty' else b'compiled')
print('RKNN compiler output')
sys.exit(1 if {outcome!r} == 'failed' else 0)
''')
    result = create(setup_conversion, {"overwrite": True, "precision": precision,
        "quantization_dataset_id": dataset.id, "mean": [-1, 2, 3], "std": [255, 255, 255], "profile": "yolov8"})
    scheduler = LocalModelConversionScheduler(session_factory=sessionmaker(bind=session.get_bind()),
        settings=service._settings, log_dir=tmp_path / "logs")
    asyncio.run(scheduler._run(result["id"]))
    session.expire_all()
    saved = session.get(ModelConversionModel, result["id"])
    assert saved.status == ("succeeded" if outcome == "success" else "failed")
    assert out.read_bytes() == (b"compiled" if outcome == "success" else b"previous")
    assert json.loads(saved.result_files_json) == (["best_3588.rknn"] if outcome == "success" else [])
    assert "RKNN compiler output" in (root / saved.log_path).read_text()
    assert not Path((tmp_path / "cwd").read_text()).exists()
    assert not list(root.glob(".*.conversion-*"))


def test_cli_rejects_invalid_numeric_triplets():
    spec = importlib.util.spec_from_file_location("export_rknn", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import argparse
    for value in ("0,0", "0,nan,0", "0,inf,0", "a,0,0"):
        with pytest.raises(argparse.ArgumentTypeError):
            module.triplet(value)


@pytest.mark.parametrize("message", [
    "E RKNN: REGTASK: The bit width of field value exceeds the limit",
    "\x1b[31mE RKNN:\x1b[0m compiler failure",
])
def test_native_compiler_error_rejected_even_with_zero_exit_code(message):
    spec = importlib.util.spec_from_file_location("export_rknn", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(RuntimeError, match="拒绝发布"):
        module.run_checked_worker([sys.executable, "-c", "print(%r)" % message])


def test_default_target_diagnostic_does_not_mask_real_errors():
    spec = importlib.util.spec_from_file_location("export_rknn", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.run_checked_worker([sys.executable, "-c", "print('E RKNN: Unkown op target: 0')"])
    with pytest.raises(RuntimeError, match="寄存器"):
        module.run_checked_worker([sys.executable, "-c", "print('E RKNN: REGTASK: exceeds the limit'); print('E RKNN: Unkown op target: 0')"])


@pytest.mark.parametrize("precision", ["fp16", "int8", "hybrid"])
def test_export_build_precision_and_calibration(tmp_path, monkeypatch, precision):
    from types import SimpleNamespace, ModuleType
    spec = importlib.util.spec_from_file_location("rknn_export_build_test", SCRIPT)
    converter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(converter)
    source = tmp_path / "input.onnx"
    source.write_bytes(b"source")
    output = tmp_path / "output.rknn"
    calls = {}

    class FakeRKNN:
        def __init__(self, **kwargs): pass
        def config(self, **kwargs): return 0
        def load_onnx(self, **kwargs): return 0
        def build(self, **kwargs):
            calls.update(kwargs)
            if kwargs['do_quantization']:
                assert Path(kwargs['dataset']).read_text() == 'calibrated image\n'
            return 0
        def export_rknn(self, path):
            Path(path).write_bytes(b"compiled")
            return 0
        def release(self): calls['released'] = True

    api = ModuleType("rknn.api")
    api.RKNN = FakeRKNN
    monkeypatch.setitem(sys.modules, "rknn.api", api)
    monkeypatch.setattr(converter, "version", lambda _: "2.5.0")
    monkeypatch.setattr(converter, "input_metadata", lambda *_: ("images", [1, 3, 8, 8], ["out"], False))
    def prepare(directory, work, *args):
        assert directory == tmp_path
        listing = work / "dataset.txt"
        listing.write_text('calibrated image\n')
        return listing
    monkeypatch.setattr(converter, "prepare_dataset", prepare)
    args = SimpleNamespace(onnx=str(source), output=str(output), std=[255]*3,
        mean=[0]*3, max_samples=200, overwrite=False, precision=precision,
        dataset_dir=str(tmp_path) if precision != "fp16" else None,
        input_shape="", profile="generic", resize_mode="letterbox", color_order="rgb",
        target_platform="rk3588")
    converter.convert(args)
    assert calls['do_quantization'] is (precision != 'fp16')
    assert calls.get('auto_hybrid', False) is (precision == 'hybrid')
    assert (calls['dataset'] is not None) is (precision != 'fp16')
    assert calls['released'] and output.read_bytes() == b'compiled'
