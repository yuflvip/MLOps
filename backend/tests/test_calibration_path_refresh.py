from pathlib import Path
import pytest
from app.infrastructure.db.models import QuantizationDatasetModel
from app.infrastructure.model_conversion import LocalModelConversionScheduler
from tests.test_model_conversion_service import build_service


@pytest.mark.parametrize('converter,extra,key', [
    ('onnx_to_hisi3403', {}, 'image_list_path'),
    ('onnx_to_hisi3403_ascend_nnn', {'quantize': True}, 'dataset_dir'),
    ('onnx_to_rk3588', {'precision': 'hybrid'}, 'dataset_dir'),
    ('onnx_to_rk3588', {'precision': 'int8'}, 'dataset_dir'),
    ('onnx_to_novatek692', {'model_family': 'different-family'}, 'quant_dir'),
])
def test_queued_task_refreshes_old_calibration_paths(tmp_path, converter, extra, key):
    session, service, _, _, _ = build_service(tmp_path)
    try:
        root = tmp_path / 'current' / 'quantization-datasets'
        directory = root / 'sample'
        images = directory / 'images'
        images.mkdir(parents=True)
        image = images / 'a.jpg'
        image.write_bytes(b'image')
        image_list = directory / 'ref_img_list.txt'
        image_list.write_text('/old/quantization-datasets/sample/images/a.jpg\n')
        dataset = QuantizationDatasetModel(name='sample', storage_path='sample')
        session.add(dataset)
        session.commit()
        scheduler = LocalModelConversionScheduler(session_factory=None, settings=service._settings,
                                                   log_dir=tmp_path / 'logs', quantization_storage_root=root)
        params = {'quantization_dataset_id': dataset.id, key: '/old/path', **extra}
        result = scheduler._refresh_calibration_paths(session, converter, params)
        expected = {'image_list_path': image_list, 'dataset_dir': images, 'quant_dir': directory}[key]
        assert result[key] == str(expected)
        assert params[key] == '/old/path'
        if key in ('image_list_path', 'quant_dir'):
            assert image_list.read_text().splitlines() == [str(image)]
    finally:
        session.close()


def test_novatek_manual_selection_refreshes_renamed_dataset_directory(tmp_path):
    session, service, _, _, _ = build_service(tmp_path)
    try:
        root = tmp_path / 'quantization-datasets'
        directory = root / 'renamed-calibration'
        images = directory / 'images'
        images.mkdir(parents=True)
        (images / 'a.jpg').write_bytes(b'image')
        dataset = QuantizationDatasetModel(name='manual', storage_path=directory.name, image_count=1)
        session.add(dataset)
        session.commit()
        scheduler = LocalModelConversionScheduler(session_factory=None, settings=service._settings,
            log_dir=tmp_path / 'logs', quantization_storage_root=root)
        params = {'quantization_dataset_id': dataset.id, 'model_family': 'original-family', 'quant_dir': '/old/path'}
        result = scheduler._refresh_calibration_paths(session, 'onnx_to_novatek692', params)
        assert result['quant_dir'] == str(directory)
        assert (directory / 'ref_img_list.txt').read_text().splitlines() == [str(images / 'a.jpg')]
        session.delete(dataset)
        session.commit()
        with pytest.raises(RuntimeError, match='量化数据集不存在'):
            scheduler._refresh_calibration_paths(session, 'onnx_to_novatek692', params)
    finally:
        session.close()
