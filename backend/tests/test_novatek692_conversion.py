import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from app.domain.common.exceptions import ExpConflictError, ExpValidationError
from app.infrastructure.config.settings import ModelConverterRuntimeSettings
from app.infrastructure.db.models import ModelConversionModel, ProjectModel, QuantizationDatasetModel
from app.infrastructure.model_conversion import LocalModelConversionScheduler
from tests.test_model_conversion_service import build_service


@pytest.fixture
def setup_conversion(tmp_path):
    session, service, queue, exp, exp_root = build_service(tmp_path)
    (exp_root / "best.onnx").write_bytes(b"source-model")
    root = tmp_path / "custom-quantization-root"
    quant = root / "vehicle-classifier"
    for name in ("config/cnn25/gen_config.txt", "config/cnn25/sim_config.txt",
                 "config/mean_data.txt", "ref_img_list.txt"):
        file = quant / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("configuration")
    (quant / "images").mkdir()
    (quant / "images/calibration.jpg").write_bytes(b"calibration")
    service._quantization_storage_root = root
    service._settings.converters["onnx_to_novatek692"] = ModelConverterRuntimeSettings(
        enabled=True, python_path=sys.executable, working_dir=str(tmp_path),
        script_path=str(tmp_path / "compiler.py"),
    )
    yield session, service, queue, exp, exp_root, quant
    session.close()


def create(service, exp, params=None):
    return service.create_conversion(exp.id, converter_code="onnx_to_novatek692",
                                     source_file="best.onnx", output_file="best_692.bin",
                                     params=params or {})


def test_quantization_directory_uses_storage_root_and_family(setup_conversion):
    _, service, queue, exp, _, quant = setup_conversion
    result = create(service, exp)
    assert result["params"]["quant_dir"] == str(quant)
    assert result["params"]["model_family"] == "vehicle-classifier"
    assert result["params"]["bit_mode"] == 1
    assert result["params"]["quan_scheme"] == 1
    assert result["params"]["stripe_perfmode"] == 1
    assert result["params"]["op_mode"] == 2
    assert result["params"]["vlc_en"] == 1
    assert result["target_format"] == "bin"
    assert queue.submitted == [result["id"]]


def manual_dataset(session, quant):
    directory = quant.parent / "manual-calibration"
    shutil.copytree(quant, directory)
    dataset = QuantizationDatasetModel(name="人工选择的量化数据", storage_path=directory.name, image_count=1)
    session.add(dataset)
    session.commit()
    return dataset, directory


def test_manual_quantization_dataset_overrides_model_family_directory(setup_conversion):
    session, service, queue, exp, _, quant = setup_conversion
    dataset, directory = manual_dataset(session, quant)
    # The family directory is unavailable; explicit selection must still work.
    quant.rename(quant.with_name("unused-family"))
    result = create(service, exp, {"quantization_dataset_id": dataset.id})
    assert result["params"]["quant_dir"] == str(directory)
    assert result["params"]["quantization_dataset_id"] == dataset.id
    assert result["params"]["quantization_dataset_name"] == dataset.name
    assert result["params"]["model_family"] == "vehicle-classifier"
    assert queue.submitted == [result["id"]]


@pytest.mark.parametrize("dataset_id", [None, True, "1", 0, -1, 999])
def test_invalid_manual_dataset_is_not_silently_replaced_by_family(setup_conversion, dataset_id):
    _, service, queue, exp, _, _ = setup_conversion
    with pytest.raises(ExpValidationError, match="量化数据集"):
        create(service, exp, {"quantization_dataset_id": dataset_id})
    assert queue.submitted == []


@pytest.mark.parametrize("problem", ["empty", "missing_config", "outside_root"])
def test_manual_dataset_validation(setup_conversion, problem):
    session, service, queue, exp, _, quant = setup_conversion
    dataset, directory = manual_dataset(session, quant)
    if problem == "empty":
        dataset.image_count = 0
    elif problem == "missing_config":
        (directory / "config/cnn25/gen_config.txt").unlink()
    else:
        dataset.storage_path = "../outside"
    session.commit()
    with pytest.raises(ExpValidationError):
        create(service, exp, {"quantization_dataset_id": dataset.id})
    assert queue.submitted == []


@pytest.mark.parametrize("params", [{"vlc_en": 2}, {"chip": True}, {"op_mode": -1},
                                    {"bit_mode": 0}, {"bit_mode": 4}, {"op_mode": 1},
                                    {"quan_scheme": 4}, {"stripe_perfmode": 2},
                                    {"use_onnx": "false"}, {"overwrite": "false"},
                                    {"quant_dir": "/arbitrary"}])
def test_rejects_invalid_parameters(setup_conversion, params):
    _, service, _, exp, _, _ = setup_conversion
    with pytest.raises(ExpValidationError):
        create(service, exp, params)


def test_missing_config_rejected(setup_conversion):
    _, service, _, exp, _, quant = setup_conversion
    (quant / "config/cnn25/gen_config.txt").unlink()
    with pytest.raises(ExpValidationError, match="配置文件"):
        create(service, exp)


def test_family_cannot_escape_storage_root(setup_conversion):
    session, service, _, exp, _, _ = setup_conversion
    session.get(ProjectModel, exp.project_id).project = "../outside"
    session.commit()
    with pytest.raises(ExpValidationError, match="模型族标识"):
        create(service, exp)


@pytest.mark.parametrize("outcome", ["success", "missing", "empty", "failure"])
@pytest.mark.parametrize("manual_selection", [False, True])
def test_scheduler_collects_only_successful_bin(setup_conversion, tmp_path, outcome, manual_selection):
    session, service, _, exp, exp_root, quant = setup_conversion
    params = {"overwrite": True, "vlc_en": 0}
    if manual_selection:
        dataset, quant = manual_dataset(session, quant)
        params["quantization_dataset_id"] = dataset.id
    output = exp_root / "best_692.bin"
    output.write_bytes(b"previous-model")
    runtime = service._settings.converters["onnx_to_novatek692"]
    Path(runtime.script_path).write_text('''import pathlib, sys
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
work = pathlib.Path(args['--exp-dir'])
assert work.joinpath(args['--model']).read_bytes() == b'source-model'
assert args['--op-mode'] == '2'
assert args['--bit-mode'] == '1'
assert args['--vlc-en'] == '0'
assert args['--use-onnx'] == 'true'
''' + f"assert args['--quant-dir'] == {str(quant)!r}\n" + f"assert str(work) != {str(exp_root)!r}\n" + f'''
pathlib.Path({str(tmp_path / 'work-path')!r}).write_text(str(work))
out = work / 'novaic_output/sdk/nvt_model.bin'
out.parent.mkdir(parents=True)
if {outcome!r} != 'missing':
    out.write_bytes(b'' if {outcome!r} == 'empty' else b'compiled-model')
print('compiler log')
sys.exit(1 if {outcome!r} == 'failure' else 0)
''')
    result = create(service, exp, params)
    scheduler = LocalModelConversionScheduler(
        session_factory=sessionmaker(bind=session.get_bind()), settings=service._settings,
        log_dir=tmp_path / "logs",
        quantization_storage_root=service._quantization_storage_root,
    )
    asyncio.run(scheduler._run(result["id"]))
    session.expire_all()
    saved = session.get(ModelConversionModel, result["id"])
    assert saved.status == ("succeeded" if outcome == "success" else "failed")
    assert output.read_bytes() == (b"compiled-model" if outcome == "success" else b"previous-model")
    assert json.loads(saved.result_files_json) == (["best_692.bin"] if outcome == "success" else [])
    assert "compiler log" in (exp_root / saved.log_path).read_text()
    assert not Path((tmp_path / "work-path").read_text()).exists()
    assert not list(exp_root.glob(".*.conversion-*"))


@pytest.mark.parametrize("params", [
    {"bit_mode": 1, "op_mode": 0, "quan_scheme": 0, "stripe_perfmode": 0},
    {"bit_mode": 2, "op_mode": 2, "quan_scheme": 2, "stripe_perfmode": 1},
    {"bit_mode": 3, "op_mode": 3, "quan_scheme": 3, "stripe_perfmode": 1},
])
def test_select_options_are_forwarded(setup_conversion, params):
    _, service, _, exp, _, _ = setup_conversion
    result = create(service, exp, params)
    for key, value in params.items():
        assert result["params"][key] == value


def test_existing_output_requires_explicit_overwrite(setup_conversion):
    _, service, _, exp, exp_root, _ = setup_conversion
    (exp_root / "best_692.bin").write_bytes(b"existing-model")
    with pytest.raises(ExpConflictError, match="已存在"):
        create(service, exp)
    assert create(service, exp, {"overwrite": True})["params"]["overwrite"] is True
