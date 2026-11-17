"""Host-wrapper lifecycle tests; fake Docker isolates failure/cancellation paths."""
import os
from pathlib import Path
import signal
import subprocess
import time

import pytest

SCRIPT = Path(os.environ.get('NNN_SCRIPT_UNDER_TEST', str(Path(__file__).parents[1] / 'scripts/model_conversion/hisi3403/ascend_nnn/export_nnn_om.sh')))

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
elif args[0]=='inspect': print('0')
elif args[0]=='rm': (root/'removed').touch()
''')
    docker.chmod(0o755)
    model=tmp_path/'source model.onnx';model.write_bytes(b'onnx')
    config=tmp_path/'aipp.cfg';config.write_text('aipp')
    output=tmp_path/'new directory'/'best'
    args=['bash',str(SCRIPT),'--model',str(model),'--input_shape','images:1,3,224,224','--insert_op_conf',str(config),'--output',str(output)]
    env=dict(os.environ,PATH=str(tmp_path)+os.pathsep+os.environ['PATH'],FAKE_ROOT=str(tmp_path),FAKE_MODE='success')
    return args,env,output.with_suffix('.om'),tmp_path

@pytest.mark.parametrize('mode',['success','empty','failed'])
def test_publication_and_cleanup(invocation,mode):
    args,env,output,root=invocation
    env['FAKE_MODE']=mode
    output.parent.mkdir();output.write_bytes(b'previous')
    result=subprocess.run(args,env=env,capture_output=True,text=True,timeout=10)
    assert (result.returncode==0)==(mode=='success'),result.stderr
    assert output.read_bytes()==(b'compiled' if mode=='success' else b'previous')
    assert (root/'removed').exists()
    assert not Path((root/'work').read_text()).exists()

def test_dry_run_and_missing_argument(invocation):
    args,env,output,root=invocation
    assert subprocess.run(args+['--dry-run'],env=env,capture_output=True,timeout=5).returncode==0
    assert not (root/'calls').exists() and not output.exists()
    assert subprocess.run(args+['--model'],env=env,capture_output=True,timeout=5).returncode!=0

def test_sigterm_removes_container(invocation):
    args,env,output,root=invocation
    env['FAKE_MODE']='block'
    process=subprocess.Popen(args,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        deadline=time.monotonic()+5
        while not (root/'started').exists():
            assert time.monotonic()<deadline
            time.sleep(.02)
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=5)==143
        assert (root/'removed').exists() and not output.exists()
        assert not Path((root/'work').read_text()).exists()
    finally:
        if process.poll() is None: process.kill();process.wait()


def test_quantization_pipeline_mounts_and_arguments(invocation):
    import json
    args,env,output,root=invocation
    images=root/'images';images.mkdir()
    result=subprocess.run(args+['--quantize','true','--dataset-dir',str(images),'--max-samples','12'],env=env,capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr
    create=next(json.loads(line) for line in (root/'calls').read_text().splitlines() if json.loads(line)[0]=='create')
    assert 'type=bind,src='+str(images)+',dst=/calibration,readonly' in create
    pipeline=create[create.index('-c')+1]
    assert 'prepare_calibration.py' in pipeline
    assert 'hisi-tool amct /helpers/quantize_amct.py' in pipeline and 'model_deploy_model.onnx' in pipeline
    assert '12' in create and output.read_bytes()==b'compiled'
    assert '--fusion_switch_file=/config/quant_fusion.cfg' in pipeline
    assert '--cpus=8' in create and '--shm-size=2g' in create


def test_quantization_requires_dataset(invocation):
    args,env,output,root=invocation
    result=subprocess.run(args+['--quantize','true'],env=env,capture_output=True,text=True,timeout=5)
    assert result.returncode!=0 and not (root/'calls').exists()
