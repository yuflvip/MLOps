import json
from pathlib import Path
import tarfile

import pytest

from app.api.routers.weight_packages import BuildRequest, PackageRequest
from app.domain.common.exceptions import ExpValidationError
from app.infrastructure.db.models import ModelConversionModel
from tests.test_weight_packages import setup_package


@pytest.mark.parametrize("has_conversion", [False, True])
def test_ascend310p_om_package_with_existing_project_config(setup_package, has_conversion):
    service, payload, root, project = setup_package
    assert "ascend310p" not in json.loads(project.packaging_json)["model_links"]
    if has_conversion:
        service.session.add(ModelConversionModel(
            exp_id=payload["exp_id"], converter_code="onnx_to_ascend310p",
            source_file="best.onnx", source_format="onnx",
            target_platform="ascend310p", target_format="om",
            output_file="best.om", status="succeeded"))
        service.session.commit()
    request = PackageRequest(exp_id=payload["exp_id"], source_file="best.om", platform="ascend310p")
    preview = service.preview(**request.model_dump())
    assert preview["package_name"] == "weight_classify_twowheel_hgnetv2b3_ascend310p_20261031.tgz"
    assert preview["runtime"] == "ascend310p"
    assert preview["links"]["ascend310p"] == "twowheel.weights"
    build = BuildRequest(**request.model_dump(), preview_token=preview["preview_token"])
    item = service.create(**build.model_dump())
    assert item["platform"] == item["runtime"] == "ascend310p"
    with tarfile.open(item["local_path"]) as archive:
        directory = Path(item["unpacked_path"]).name
        model_name = item["package_name"].removeprefix("weight_").removesuffix(".tgz") + ".om"
        assert archive.extractfile(f"{directory}/{model_name}").read() == (root / "best.om").read_bytes()
        script = archive.extractfile(f"{directory}/mklink.sh").read().decode()
        assert f"ln -sfn {directory}/{model_name} twowheel.weights" in script
        assert f"{directory}/classify_two_wheel.cfg twowheel.cfg" in script
        assert f"{directory}/classify_two_wheel.names twowheel.names" in script
    assert service.list(platform="ascend310p")["total"] == 1
    assert service.list(platform="3403")["total"] == 0
    assert service.download(item["id"])[0].is_file()


@pytest.mark.parametrize("filename, content", [("best.onnx", b"onnx"), ("empty.om", b"")])
def test_ascend310p_rejects_non_om_and_empty_models(setup_package, filename, content):
    service, payload, root, _ = setup_package
    (root / filename).write_bytes(content)
    with pytest.raises(ExpValidationError, match="模型文件为空或格式与平台不匹配"):
        service.preview(exp_id=payload["exp_id"], source_file=filename, platform="ascend310p")
