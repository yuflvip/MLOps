"""310P request validation and scheduler/Docker publication regression tests."""
import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import time

import pytest
from sqlalchemy.orm import sessionmaker

from app.domain.common.exceptions import ExpConflictError, ExpValidationError
from app.infrastructure.config.settings import ModelConverterRuntimeSettings
from app.infrastructure.db.models import ModelConversionModel
from app.infrastructure.model_conversion.local_scheduler import LocalModelConversionScheduler
from tests.test_model_conversion_service import build_service
from tests.test_onnx_inputs import model

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / 'scripts/model_conversion/ascend310p3/export_om.sh'


@pytest.fixture
def setup(tmp_path):
    session, service, queue, exp, root = build_service(tmp_path)
    (root/'best.onnx').write_bytes(model([('images', [1, 3, 16, 16])]))
    service._settings.converters['onnx_to_ascend310p'] = ModelConverterRuntimeSettings(
        enabled=True, python_path='/usr/bin/bash', script_path=str(SCRIPT),
        working_dir=str(SCRIPT.parent), docker_image='ascend310p-tools:cann9.2.1-amct0.24.1-r1')
    yield session, service, queue, exp, root
    session.close()


def create(setup, params=None, **kwargs):
    _, service, _, exp, _ = setup
    return service.create_conversion(exp.id, converter_code='onnx_to_ascend310p',
        source_file='best.onnx', output_file=kwargs.get('output_file', 'ascend310p_output/best.om'),
        params={'input_shape': 'images:1,3,16,16', **(params or {})})


def test_defaults_and_no_dataset(setup):
    result = create(setup)
    assert result['status'] == 'queued'
    assert result['target_platform'] == 'ascend310p' and result['target_format'] == 'om'
    assert result['params'] == dict(input_shape='images:1,3,16,16', soc_version='Ascend310P3',
        precision_mode_v2='mixed_float16', output_type='', insert_op_conf='none', enable_single_stream=True, enable_small_channel=1,
        overwrite=False, dry_run=False)
    assert setup[2].submitted == [result['id']]


@pytest.mark.parametrize('params', [
    {'input_shape': 'wrong:1,3,16,16'}, {'input_shape': 'images:1,3,32,32'},
    {'input_shape': 'images:1,3,0,16'}, {'soc_version': 'OPTG'},
    {'soc_version': ['Ascend310P3']}, {'precision_mode_v2': 'int8'},
    {'insert_op_conf': '../outside.cfg'}, {'insert_op_conf': '/tmp/outside.cfg'}, {'enable_single_stream': 'true'}, {'enable_small_channel': True},
    {'enable_small_channel': 2}, {'enable_small_channel': '1'}, {'output_type': 'INT8'}, {'overwrite': 'false'}, {'dry_run': 1}, {'compile_mode': '6'},
])
def test_reject_invalid_options(setup, params):
    with pytest.raises(ExpValidationError): create(setup, params)
    assert not setup[2].submitted


def test_dynamic_shape_can_be_fixed_and_invalid_model_is_rejected(setup):
    root = setup[-1]
    (root/'best.onnx').write_bytes(model([('images', ['batch', 3, None, 16])]))
    assert create(setup)['params']['input_shape'] == 'images:1,3,16,16'
    (root/'best.onnx').write_bytes(b'invalid')
    with pytest.raises(ExpValidationError): create(setup)
    (root/'best.onnx').write_bytes(model([('images', [1,3,16,16]), ('info', [1,2])]))
    with pytest.raises(ExpValidationError): create(setup)


def test_overwrite_protection_and_output_confinement(setup):
    output = setup[-1]/'ascend310p_output/best.om'; output.parent.mkdir(); output.write_bytes(b'old')
    with pytest.raises(ExpConflictError): create(setup)
    assert create(setup, {'overwrite': True})['status'] == 'queued'
    for path in ('../outside.om', '/tmp/outside.om', 'model.bin'):
        with pytest.raises(ExpValidationError): create(setup, output_file=path)
    assert output.read_bytes() == b'old'


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    path = tmp_path/'docker'
    path.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys, time
root=pathlib.Path(os.environ['FAKE_ROOT']); args=sys.argv[1:]
with (root/'calls').open('a') as f: f.write(json.dumps(args)+'\\n')
if args[0]=='create':
    work=next(a.split('src=',1)[1].split(',dst=')[0] for a in args if a.endswith(',dst=/work'))
    (root/'work').write_text(work)
elif args[0]=='start':
    (root/'started').touch()
    mode=os.environ.get('FAKE_MODE','success')
    if mode=='block':
        while not (root/'removed').exists(): time.sleep(.01)
        sys.exit(137)
    if mode in ('failed','oom'): sys.exit(1)
    if mode!='empty': (pathlib.Path((root/'work').read_text())/'model.om').write_bytes(b'compiled')
elif args[0]=='inspect': print('true' if 'OOMKilled' in args[2] and os.environ.get('FAKE_MODE')=='oom' else '0')
elif args[0]=='rm': (root/'removed').touch()
''')
    path.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path)+os.pathsep+os.environ['PATH'])
    monkeypatch.setenv('FAKE_ROOT', str(tmp_path))
    return tmp_path


@pytest.mark.parametrize('mode', ['success', 'failed', 'empty', 'oom'])
def test_scheduler_publishes_only_success_and_retains_logs(setup, fake_docker, monkeypatch, mode):
    monkeypatch.setenv('FAKE_MODE', mode)
    session, service, _, _, root = setup
    output=root/'ascend310p_output/best.om';output.parent.mkdir();output.write_bytes(b'previous')
    result=create(setup, {'overwrite': True, 'precision_mode_v2': 'origin', 'output_type': 'FP32'})
    scheduler=LocalModelConversionScheduler(session_factory=sessionmaker(bind=session.get_bind()),
        settings=service._settings, log_dir=root/'logs')
    asyncio.run(scheduler._run(result['id']))
    session.expire_all();saved=session.get(ModelConversionModel,result['id'])
    assert saved.status == ('succeeded' if mode=='success' else 'failed'), saved.error_message
    assert output.read_bytes() == (b'compiled' if mode=='success' else b'previous')
    assert (root/saved.log_path).is_file() and 'ascend310p-' in saved.log_path
    assert (fake_docker/'removed').exists()
    assert not Path((fake_docker/'work').read_text()).exists()
    create_args=next(json.loads(line) for line in (fake_docker/'calls').read_text().splitlines() if json.loads(line)[0]=='create')
    assert '--network' in create_args and '--user' in create_args
    assert not any(a.startswith(('--memory','--privileged','--device')) for a in create_args)
    assert create_args[create_args.index('--precision_mode_v2')+1] == 'origin'
    assert create_args[create_args.index('--output_type')+1] == 'FP32'
    assert create_args[create_args.index('--enable_single_stream')+1] == 'true'
    assert create_args[create_args.index('--enable_small_channel')+1] == '1'
    if mode=='oom': assert 'OOM' in saved.error_message


def test_dry_run_does_not_connect_docker(setup, fake_docker):
    session, service, _, _, root=setup
    result=create(setup, {'dry_run': True})
    scheduler=LocalModelConversionScheduler(session_factory=sessionmaker(bind=session.get_bind()),
        settings=service._settings, log_dir=root/'logs')
    asyncio.run(scheduler._run(result['id']))
    session.expire_all();saved=session.get(ModelConversionModel,result['id'])
    assert saved.status=='succeeded' and json.loads(saved.result_files_json)==[]
    assert not (fake_docker/'calls').exists()


def test_sigterm_cleans_container_and_preserves_output(setup, fake_docker, monkeypatch):
    monkeypatch.setenv('FAKE_MODE','block')
    root=setup[-1];output=root/'model'
    output.with_suffix('.om').write_bytes(b'previous')
    command=['bash',str(SCRIPT),'--model',str(root/'best.onnx'),'--input_shape','images:1,3,16,16','--output',str(output)]
    process=subprocess.Popen(command,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        deadline=time.monotonic()+5
        while not (fake_docker/'started').exists():
            assert time.monotonic()<deadline
            time.sleep(.02)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=5)==143
        assert (fake_docker/'removed').exists()
        assert output.with_suffix('.om').read_bytes()==b'previous'
        assert not Path((fake_docker/'work').read_text()).exists()
    finally:
        if process.poll() is None: process.kill();process.wait()


def test_optimizations_can_be_disabled(setup, fake_docker):
    session, service, _, _, root = setup
    result = create(setup, {'enable_single_stream': False, 'enable_small_channel': 0})
    scheduler = LocalModelConversionScheduler(session_factory=sessionmaker(bind=session.get_bind()),
        settings=service._settings, log_dir=root/'logs')
    asyncio.run(scheduler._run(result['id']))
    session.expire_all()
    assert session.get(ModelConversionModel, result['id']).status == 'succeeded'
    args = next(json.loads(line) for line in (fake_docker/'calls').read_text().splitlines() if json.loads(line)[0]=='create')
    assert args[args.index('--enable_single_stream')+1] == 'false'
    assert args[args.index('--enable_small_channel')+1] == '0'



@pytest.mark.parametrize('filename,height,width', [
    ('insert_op_yolo.cfg', 640, 640), ('insert_op_yolo.cfg', 320, 640),
    ('insert_op_yolo.cfg', 16, 32), ('insert_op_hgnet.cfg', 224, 224),
    ('insert_op_hgnet.cfg', 128, 256),
])
def test_selected_config_is_mounted_directly_and_not_generated(setup, fake_docker, filename, height, width):
    session, service, _, _, root = setup
    (root/'best.onnx').write_bytes(model([('images',[1,3,height,width])]))
    config = SCRIPT.parent/'configs'/filename
    before = config.read_bytes()
    result = create(setup, {'input_shape': f'images:1,3,{height},{width}', 'insert_op_conf':filename})
    assert result['params']['insert_op_conf'] == filename
    assert 'aipp_profile' not in result['params'] and 'aipp_input_order' not in result['params']
    scheduler = LocalModelConversionScheduler(session_factory=sessionmaker(bind=session.get_bind()),
        settings=service._settings, log_dir=root/'logs')
    asyncio.run(scheduler._run(result['id']))
    session.expire_all()
    assert session.get(ModelConversionModel, result['id']).status == 'succeeded'
    args = next(json.loads(line) for line in (fake_docker/'calls').read_text().splitlines() if json.loads(line)[0]=='create')
    assert args[args.index('--insert_op_conf')+1] == '/config/' + filename
    assert f'type=bind,src={config},dst=/config/{filename},readonly' in args
    assert config.read_bytes() == before
    assert not any('/work/aipp.cfg' in value for value in args)


def test_config_size_mismatch_is_reported_before_starting_task(setup, tmp_path):
    config = tmp_path/'configs'/'insert_op_yolo.cfg'
    config.parent.mkdir()
    config.write_text('aipp_op {\n src_image_size_w: 640\n src_image_size_h: 640\n}\n')
    setup[1]._settings.converters['onnx_to_ascend310p'].script_path = str(tmp_path/'export_om.sh')
    with pytest.raises(ExpValidationError,match='与输入 Shape 不一致'):
        create(setup, {'insert_op_conf':'insert_op_yolo.cfg'})
    assert not setup[2].submitted


def test_aipp_requires_single_three_channel_image(setup):
    root = setup[-1]
    (root/'best.onnx').write_bytes(model([('images', [2, 3, 640, 640])]))
    with pytest.raises(ExpValidationError, match='batch=1'):
        create(setup, {'input_shape':'images:2,3,640,640', 'insert_op_conf':'insert_op_yolo.cfg'})


def test_config_validation_reads_original_bytes_and_never_rewrites(tmp_path):
    import importlib.util
    spec=importlib.util.spec_from_file_location('compile_310p',SCRIPT.parent/'compile.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    text=(SCRIPT.parent/'configs/insert_op_hgnet.cfg').read_text()
    text=text.replace('min_chn_0: 123.675', 'min_chn_0: 100.5').replace('rbuv_swap_switch: true','rbuv_swap_switch: false')
    text=text.replace('crop: false', 'src_image_size_w: 224\n    src_image_size_h: 224\n    crop: false')
    source=tmp_path/'aipp.cfg';source.write_text(text)
    assert module.validate_aipp_config(source,224,224) == text
    with pytest.raises(ValueError,match='不会自动改写'):
        module.validate_aipp_config(source,128,256)
    assert source.read_text() == text


@pytest.mark.parametrize('fields,valid', [
    ('', True),
    ('src_image_size_w: 0\n src_image_size_h: 0', True),
    ('src_image_size_w: 32\n src_image_size_h: 16', True),
    ('src_image_size_w: 32 # explicit width\n crop: false\n padding: false', True),
    ('src_image_size_w: 0\n src_image_size_h: 16', True),
    ('src_image_size_w: 640', False),
    ('src_image_size_w: -1', False),
    ('src_image_size_h: invalid', False),
    ('src_image_size_w:', False),
    ('src_image_size_w: 0\n src_image_size_w: 32', False),
    ('crop: true', False),
    ('padding: true\n src_image_size_w: 0\n src_image_size_h: 0', False),
    ('crop: true\n src_image_size_w: 32\n src_image_size_h: 16', True),
])
def test_service_and_compiler_accept_same_aipp_dimensions(setup, tmp_path, fields, valid):
    import importlib.util
    spec = importlib.util.spec_from_file_location('compile_310p', SCRIPT.parent/'compile.py')
    compiler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compiler)
    config = tmp_path/'configs'/'insert_op_yolo.cfg'
    config.parent.mkdir()
    text = 'aipp_op {\n aipp_mode: static\n input_format: RGB888_U8\n ' + fields + '\n}\n'
    config.write_text(text)
    (setup[-1]/'best.onnx').write_bytes(model([('images', [1, 3, 16, 32])]))
    setup[1]._settings.converters['onnx_to_ascend310p'].script_path = str(tmp_path/'export_om.sh')
    params = {'input_shape': 'images:1,3,16,32', 'insert_op_conf': config.name}
    if valid:
        assert create(setup, params)['status'] == 'queued'
        assert compiler.validate_aipp_config(config, 16, 32) == text
    else:
        with pytest.raises(ExpValidationError):
            create(setup, params)
        with pytest.raises(ValueError):
            compiler.validate_aipp_config(config, 16, 32)
        assert not setup[2].submitted
    assert config.read_text() == text
