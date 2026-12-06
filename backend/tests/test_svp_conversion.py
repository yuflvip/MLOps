"""SVP PTQ/QAT request validation, queued execution, and isolated publication."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import signal
import subprocess
import time

import pytest

from app.domain.common.exceptions import ExpValidationError
from app.infrastructure.model_conversion.local_scheduler import LocalModelConversionScheduler
from app.infrastructure.db.models import ModelConversionModel
from tests.test_model_conversion_service import build_service

SCRIPT_DIR = Path(__file__).parents[1] / 'scripts/model_conversion/hisi3403/svp_nnn'
SCRIPT = SCRIPT_DIR / 'export_svpnnn_om.sh'


def test_qat_request_and_scheduler_without_dataset(tmp_path):
    session, service, _, exp, root = build_service(tmp_path)
    (root / 'model.onnx').write_bytes(b'onnx')
    (root / 'record.txt').write_text('layer { quant_param {} }')
    result = service.create_conversion(exp.id, converter_code='onnx_to_hisi3403',
        source_file='model.onnx', output_file='model.om',
        params={'quantization_method': 'qat', 'gfpq_param_file': 'record.txt',
                'input_shape': 'images:1,3,16,16', 'dry_run': True})
    assert result['params']['gfpq_param_file'] == 'record.txt'
    assert result['params']['insert_op_conf'] == 'none'
    assert 'quantization_dataset_id' not in result['params']
    runtime = service._settings.converters['onnx_to_hisi3403']
    runtime.script_path = str(SCRIPT)
    runtime.working_dir = str(SCRIPT_DIR)
    from sqlalchemy.orm import sessionmaker
    scheduler = LocalModelConversionScheduler(session_factory=sessionmaker(bind=session.get_bind()),
        settings=service._settings, log_dir=tmp_path / 'logs',
        quantization_storage_root=tmp_path / 'nonexistent-dataset-root')
    asyncio.run(scheduler._run(result['id']))
    session.expire_all()
    saved = session.get(ModelConversionModel, result['id'])
    assert saved.status == 'succeeded', saved.error_message
    assert json.loads(saved.params_json)['gfpq_param_file'] == 'record.txt'
    assert '--gfpq_param_file=' in (root / saved.log_path).read_text()
    assert not (root / 'model.om').exists()
    session.close()


@pytest.mark.parametrize('record', ['', '../outside.txt', '/tmp/outside.txt', 'missing.txt', 'empty.txt', 'model.onnx', 'escape.txt'])
def test_qat_rejects_invalid_record(tmp_path, record):
    session, service, _, exp, root = build_service(tmp_path)
    (root / 'model.onnx').write_bytes(b'onnx')
    (root / 'empty.txt').touch()
    outside = tmp_path / 'outside.txt'; outside.write_text('layer {}')
    (root / 'escape.txt').symlink_to(outside)
    with pytest.raises(ExpValidationError):
        service.create_conversion(exp.id, converter_code='onnx_to_hisi3403',
            source_file='model.onnx', output_file='model.om',
            params={'quantization_method': 'qat', 'gfpq_param_file': record})
    session.close()


@pytest.fixture
def invocation(tmp_path):
    docker = tmp_path / 'docker'
    docker.write_text('''#!/usr/bin/env python3
import json, os, pathlib, sys, time
root=pathlib.Path(os.environ['FAKE_ROOT']); args=sys.argv[1:]
with (root/'calls').open('a') as f: f.write(json.dumps(args)+'\\n')
if args[0]=='create':
    work=next(a.split('src=',1)[1].split(',dst=')[0] for a in args if a.endswith(',dst=/work'))
    (root/'work').write_text(work)
elif args[0]=='start':
    (root/'started').touch()
    if os.environ['FAKE_MODE']=='block':
        while not (root/'removed').exists(): time.sleep(.01)
        sys.exit(137)
    if os.environ['FAKE_MODE']=='failed': sys.exit(9)
    if os.environ['FAKE_MODE']!='empty':
        (pathlib.Path((root/'work').read_text())/'model.om').write_bytes(b'compiled')
elif args[0]=='inspect': print('true' if 'OOMKilled' in args[2] and os.environ.get('FAKE_OOM')=='1' else '0')
elif args[0]=='rm': (root/'removed').touch()
''')
    docker.chmod(0o755)
    model=tmp_path/'source model.onnx'; model.write_bytes(b'onnx')
    record=tmp_path/'record.txt'; record.write_text('layer { quant_param {} }')
    images=tmp_path/'ref_img_list.txt'; images.write_text('/unused.jpg\n')
    output=tmp_path/'out'/'best'
    args=['bash', str(SCRIPT), '--model', str(model), '--output', str(output)]
    env=dict(os.environ, PATH=str(tmp_path)+os.pathsep+os.environ['PATH'], FAKE_ROOT=str(tmp_path), FAKE_MODE='success')
    return args, env, output.with_suffix('.om'), tmp_path


@pytest.mark.parametrize('method', ['ptq', 'qat'])
@pytest.mark.parametrize('mode', ['success', 'empty', 'failed'])
def test_publication_cleanup_and_mode_options(invocation, method, mode):
    args, env, output, root = invocation
    if method == 'ptq':
        args += ['--image_list', str(root/'ref_img_list.txt'), '--compile_mode', '6']
    else:
        args += ['--quantization_method', 'qat', '--gfpq_param_file', str(root/'record.txt'), '--insert_op_conf', 'none']
    env['FAKE_MODE']=mode
    output.parent.mkdir(); output.write_bytes(b'previous')
    result=subprocess.run(args, env=env, capture_output=True, text=True, timeout=10)
    assert (result.returncode == 0) == (mode == 'success'), result.stderr
    assert output.read_bytes() == (b'compiled' if mode == 'success' else b'previous')
    assert (root/'removed').exists()
    assert not Path((root/'work').read_text()).exists()
    create=next(json.loads(line) for line in (root/'calls').read_text().splitlines() if json.loads(line)[0]=='create')
    assert '--network' in create and '--user' in create
    assert '--privileged' not in create
    assert not any(a.startswith(('--memory', '--memory-swap')) for a in create)
    if method == 'qat':
        assert '--gfpq_param_file=/config/quant_param_record.txt' in create
        assert not any(a.startswith(('--image_list=', '--compile_mode=', '--quant_mode=')) for a in create)
    else:
        assert '--compile_mode=6' in create
        assert '--image_list=/calibration/ref_img_list.txt' in create


def test_cancellation_preserves_output(invocation):
    args, env, output, root=invocation
    args += ['--image_list', str(root/'ref_img_list.txt')]
    env['FAKE_MODE']='block'
    output.parent.mkdir();output.write_bytes(b'previous')
    process=subprocess.Popen(args, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline=time.monotonic()+5
        while not (root/'started').exists():
            assert time.monotonic()<deadline
            time.sleep(.02)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=5)==143
        assert (root/'removed').exists()
        assert not Path((root/'work').read_text()).exists()
        assert output.read_bytes()==b'previous'
    finally:
        if process.poll() is None: process.kill();process.wait()


def test_cli_rejects_incomplete_or_mixed_modes_without_docker(invocation):
    args, env, _, root=invocation
    for extra in (['--model'], ['--quantization_method', 'qat'],
                  ['--quantization_method', 'qat', '--gfpq_param_file', str(root/'record.txt'), '--image_list', str(root/'ref_img_list.txt')]):
        assert subprocess.run(args+extra,env=env,capture_output=True,timeout=5).returncode != 0
    assert not (root/'calls').exists()


def test_image_list_rebase_and_escape(tmp_path):
    spec=importlib.util.spec_from_file_location('svp_convert',SCRIPT_DIR/'convert.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    images=tmp_path/'mount';images.mkdir();(images/'image.png').touch()
    source=tmp_path/'source.txt';target=tmp_path/'mapped.txt'
    source.write_text('/old/dataset/image.png\nimage.png\n')
    assert module.calibration_list(source,Path('/old/dataset'),target,images)==2
    assert target.read_text().splitlines()==[str(images/'image.png')]*2
    for value in ('/outside/image.png', '../outside.png', 'missing.png'):
        source.write_text(value+'\n')
        with pytest.raises(ValueError): module.calibration_list(source,Path('/old/dataset'),target,images)


def test_oom_has_actionable_error_and_preserves_previous_model(invocation):
    args, env, output, root = invocation
    args += ['--image_list', str(root/'ref_img_list.txt')]
    env.update(FAKE_MODE='failed', FAKE_OOM='1')
    output.parent.mkdir(); output.write_bytes(b'previous')
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert 'OOM' in result.stderr and '未设置内存上限' in result.stderr
    assert output.read_bytes() == b'previous'
    assert (root/'removed').exists()
