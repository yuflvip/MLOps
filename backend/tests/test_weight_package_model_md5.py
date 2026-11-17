import hashlib
import json
from pathlib import Path
import tarfile

from app.application.services.exp_service import ExpService
from app.infrastructure.db.models import WeightPackageModel
from tests.test_weight_packages import setup_package, build


def test_model_md5_matches_artifact_and_archived_model(setup_package):
    service, payload, root, _ = setup_package
    artifact_md5 = ExpService(exp_repository=None, project_repository=None)._md5(root / 'best.om')
    item = build(service, payload)
    record = service.session.get(WeightPackageModel, item['id'])
    snapshot = json.loads(record.snapshot_json)
    assert snapshot['model_md5'] == item['model_md5'] == artifact_md5
    with tarfile.open(item['local_path']) as archive:
        member = f"{Path(item['unpacked_path']).name}/{snapshot['model_filename']}"
        assert hashlib.md5(archive.extractfile(member).read()).hexdigest() == item['model_md5']
    assert hashlib.md5(Path(item['local_path']).read_bytes()).hexdigest() != item['model_md5']


def test_model_md5_is_snapshot_and_updates_only_on_repack(setup_package):
    service, payload, root, _ = setup_package
    item = build(service, payload)
    original = item['model_md5']
    (root / 'best.om').write_bytes(b'replacement-model')
    assert service.list()['items'][0]['model_md5'] == original
    replaced = build(service, payload, overwrite=True)
    assert replaced['model_md5'] == hashlib.md5(b'replacement-model').hexdigest()
    assert replaced['model_md5'] != original
    (root / 'best.om').unlink()
    assert service.list()['items'][0]['model_md5'] == replaced['model_md5']


def test_legacy_package_does_not_use_current_source_hash(setup_package):
    service, payload, root, _ = setup_package
    item = build(service, payload)
    record = service.session.get(WeightPackageModel, item['id'])
    snapshot = json.loads(record.snapshot_json)
    del snapshot['model_md5']
    record.snapshot_json = json.dumps(snapshot)
    service.session.commit()
    (root / 'best.om').write_bytes(b'unrelated-new-model')
    assert service.list()['items'][0]['model_md5'] is None
