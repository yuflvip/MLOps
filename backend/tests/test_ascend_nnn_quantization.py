from pathlib import Path
import importlib.util

import pytest

from app.domain.common.exceptions import ExpValidationError
from app.infrastructure.config.settings import ModelConverterRuntimeSettings
from app.infrastructure.db.models import QuantizationDatasetModel
from app.infrastructure.model_conversion import LocalModelConversionScheduler
from tests.test_model_conversion_service import build_service


@pytest.fixture
def setup(tmp_path):
    session,service,queue,exp,root=build_service(tmp_path)
    (root/'best.onnx').write_bytes(b'onnx')
    service._quantization_storage_root=tmp_path/'datasets'
    images=service._quantization_storage_root/'hgnet'/'images';images.mkdir(parents=True)
    ds=QuantizationDatasetModel(name='HGNET',storage_path=str(images.parent),image_count=2,size_bytes=10)
    session.add(ds);session.commit()
    yield session,service,queue,exp,root,ds
    session.close()


def test_selected_dataset_and_scheduler_arguments(setup,tmp_path):
    _,service,queue,exp,root,ds=setup
    result=service.create_conversion(exp.id,converter_code='onnx_to_hisi3403_ascend_nnn',source_file='best.onnx',output_file='nnn/best.om',params={'input_shape':'images:1,3,224,224','quantize':True,'quantization_dataset_id':ds.id})
    params=result['params']
    assert params['quantization_dataset_id']==ds.id
    assert params['dataset_dir']==str(Path(ds.storage_path)/'images')
    assert result['output_file']=='nnn/best.om' and queue.submitted==[result['id']]
    (tmp_path/'configs').mkdir();(tmp_path/'configs/insert_op_nnn_hgnet.cfg').write_text('config')
    scheduler=object.__new__(LocalModelConversionScheduler)
    command=scheduler._build_ascend_nnn_command(runtime=ModelConverterRuntimeSettings(enabled=True,python_path='/bin/bash',script_path=str(tmp_path/'export.sh'),working_dir=str(tmp_path)),source_path=root/'best.onnx',output_path=root/'nnn/best.om',params=params)
    assert command[command.index('--dataset-dir')+1]==params['dataset_dir']
    assert params['max_samples']==0
    assert command[command.index('--max-samples')+1]=='0'
    assert command[command.index('--quantize')+1]=='true'
    assert command[command.index('--output')+1]==str(root/'nnn/best')


@pytest.mark.parametrize('extra',[{'quantize':True},{'quantize':'true'},{'quantize':True,'quantization_dataset_id':True},{'max_samples':-1},{'max_samples':True},{'quantize':True,'input_shape':'images:2,3,224,224'}])
def test_invalid_quantization(setup,extra):
    with pytest.raises(ExpValidationError):
        setup[1]._validate_ascend_nnn_params({'input_shape':'images:1,3,224,224',**extra})


def test_dataset_escape_rejected(setup,tmp_path):
    _,service,_,_,_,ds=setup
    outside=tmp_path/'outside';(outside/'images').mkdir(parents=True)
    ds.storage_path=str(outside)
    with pytest.raises(ExpValidationError,match='存储根目录'):
        service._validate_ascend_nnn_params({'input_shape':'images:1,3,224,224','quantize':True,'quantization_dataset_id':ds.id})


def test_aipp_calibration_matches_normalization():
    folder=Path(__file__).parents[1]/'scripts/model_conversion/hisi3403/ascend_nnn'
    spec=importlib.util.spec_from_file_location('prepare_calibration',folder/'prepare_calibration.py')
    helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
    means,scales=helper.aipp_values(folder/'configs/insert_op_nnn_hgnet.cfg',[1,3,224,224])
    assert means==[123.675,116.28,103.53]
    for std,scale in zip([58.395,57.12,57.375],scales):
        assert scale==pytest.approx(1/std)
    with pytest.raises(ValueError,match='size'):
        helper.aipp_values(folder/'configs/insert_op_nnn_hgnet.cfg',[1,3,640,640])


def test_default_calibration_uses_all_images(tmp_path):
    folder=Path(__file__).parents[1]/'scripts/model_conversion/hisi3403/ascend_nnn'
    spec=importlib.util.spec_from_file_location('prepare_calibration_all',folder/'prepare_calibration.py')
    helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
    for i in range(45):
        (tmp_path/('%03d.jpg' % i)).write_bytes(b'image')
    (tmp_path/'notes.txt').write_text('not an image')
    images=helper.calibration_images(tmp_path)
    assert len(images)==45
    assert images==sorted(images)
    assert len(helper.calibration_images(tmp_path,10))==10
