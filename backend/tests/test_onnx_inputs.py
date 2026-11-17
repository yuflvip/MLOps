from pathlib import Path
from types import SimpleNamespace
import pytest
from app.application.services.exp_service import ExpService
from app.infrastructure.onnx_metadata import inspect_onnx
from app.domain.common.exceptions import ExpValidationError


def varint(value):
    result=bytearray()
    while value>127:
        result.append((value & 127)|128);value >>= 7
    result.append(value)
    return bytes(result)


def field(number,content):
    return varint(number*8+2)+varint(len(content))+content


def model(inputs, initializers=()):
    graph=b""
    for name,dimensions in inputs:
        shape=b""
        for value in dimensions:
            dim=b"\x08"+varint(value) if isinstance(value,int) else field(2,value.encode()) if value else b""
            shape+=field(1,dim)
        tensor_type=b"\x08\x01"+field(2,shape)
        graph+=field(11,field(1,name.encode())+field(2,field(1,tensor_type)))
    for name in initializers:graph+=field(5,field(8,name.encode()))
    return b"\x08\x0a"+field(7,graph)


def service_at(root):
    exp=SimpleNamespace(id=7,resolved_path=str(root))
    return ExpService(exp_repository=SimpleNamespace(get_by_id=lambda id: exp if id==7 else None),project_repository=None)


def test_real_input_name_and_rectangular_dimensions(tmp_path):
    path=tmp_path/"best.onnx";path.write_bytes(model([("actual_input",[1,3,128,256])]))
    parsed=inspect_onnx(path)
    assert parsed["inputs"]==[{"name":"actual_input","dimensions":[1,3,128,256]}]
    result=service_at(tmp_path).get_onnx_inputs(7,"best.onnx")
    assert result["input_shape"]=="actual_input:1,3,128,256"
    assert not result["warnings"]


def test_dynamic_dimensions_are_reported_without_guessing(tmp_path):
    path=tmp_path/"dynamic.onnx";path.write_bytes(model([("data",["batch",3,None,224])]))
    result=service_at(tmp_path).get_onnx_inputs(7,"dynamic.onnx")
    assert result["input_shape"] is None
    assert result["inputs"][0]["dimensions"]==["batch",3,None,224]
    assert result["shape_template"]=="data:?,3,?,224"
    assert "动态" in result["warnings"][0]
    assert inspect_onnx(path)["input_dimensions"]==[0,3,0,224]


def test_initializers_are_not_treated_as_model_inputs(tmp_path):
    path=tmp_path/"weights.onnx"
    path.write_bytes(model([("weights",[3,3]),("image_tensor",[1,3,224,224])],initializers=["weights"]))
    result=service_at(tmp_path).get_onnx_inputs(7,"weights.onnx")
    assert result["input_shape"]=="image_tensor:1,3,224,224"
    assert len(result["inputs"])==1


def test_multiple_inputs_do_not_silently_choose_first(tmp_path):
    path=tmp_path/"multi.onnx";path.write_bytes(model([("image",[1,3,224,224]),("info",[1,2])]))
    result=service_at(tmp_path).get_onnx_inputs(7,"multi.onnx")
    assert result["input_shape"] is None and len(result["inputs"])==2
    assert "2个实际输入" in result["warnings"][0]


@pytest.mark.parametrize("dimensions", [[1,3,224], [0,3,224,224]])
def test_non_four_dimensional_and_unknown_shape_warn(tmp_path,dimensions):
    path=tmp_path/"shape.onnx";path.write_bytes(model([("images",dimensions)]))
    result=service_at(tmp_path).get_onnx_inputs(7,"shape.onnx")
    assert result["input_shape"] is None and result["warnings"]


def test_parse_failure_and_paths_are_checked(tmp_path):
    service=service_at(tmp_path)
    (tmp_path/"invalid.onnx").write_bytes(b"not an onnx")
    (tmp_path/"model.pth").write_bytes(b"weights")
    for path in ("invalid.onnx","../outside.onnx","model.pth"):
        with pytest.raises(ExpValidationError):service.get_onnx_inputs(7,path)


def test_onnx_metadata_api(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.routers.exps import router
    from app.api.routers import get_exp_service,get_request_context
    from app.api.errors.http import install_http_error_handlers
    (tmp_path/"input.onnx").write_bytes(model([("tensor",[1,3,320,640])]))
    app=FastAPI();app.include_router(router);install_http_error_handlers(app)
    app.dependency_overrides[get_exp_service]=lambda:service_at(tmp_path)
    app.dependency_overrides[get_request_context]=lambda:SimpleNamespace(request_id="test")
    with TestClient(app) as client:
        response=client.get('/exps/7/onnx-inputs',params={"path":"input.onnx"})
        assert response.status_code==200
        assert response.json()["data"]["input_shape"]=="tensor:1,3,320,640"
        assert client.get('/exps/7/onnx-inputs',params={"path":"../escape.onnx"}).status_code==400
