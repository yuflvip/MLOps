import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


def helper():
    path=Path(__file__).parents[1]/'scripts/model_conversion/hisi3403/ascend_nnn/quantize_amct.py'
    spec=importlib.util.spec_from_file_location('quantize_amct',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_hgnet_ptq_preserves_stem_and_head_only():
    nodes=[SimpleNamespace(name='/stem/conv%d'%i,op_type='Conv') for i in range(5)]
    nodes += [SimpleNamespace(name='/head/fc/Gemm',op_type='Gemm'),SimpleNamespace(name='/stages/conv',op_type='Conv')]
    layers=helper().float_layers(SimpleNamespace(graph=SimpleNamespace(node=nodes)))
    assert len(layers)==6
    assert '/head/fc/Gemm' in layers and '/stages/conv' not in layers


def test_unknown_model_cannot_silently_use_hgnet_profile():
    with pytest.raises(ValueError,match='HGNET'):
        helper().float_layers(SimpleNamespace(graph=SimpleNamespace(node=[])))


def test_quantization_fusion_profile_matches_verified_config():
    path=Path(__file__).parents[1]/'scripts/model_conversion/hisi3403/ascend_nnn/configs/hgnet_int8_ub_off.cfg'
    assert json.loads(path.read_text())=={'Switch':{'UBFusion':{'ALL':'off'}}}
