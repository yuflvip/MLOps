from datetime import timedelta
import json
import sqlite3
from pathlib import Path

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.routers import get_container
from app.api.routers.corenoc import router, get_service
from app.api.errors.http import install_http_error_handlers
from app.api.schemas.corenoc import ReleaseInput
from app.application.services.corenoc_release_service import CorenocReleaseService, now
from app.domain.common.exceptions import ExpConflictError, ExpValidationError
from app.infrastructure.config.corenoc import CorenocConfig, CorenocProject, CorenocSettings
from app.infrastructure.config.loader import ConfigFileParseError, load_settings
from app.infrastructure.corenoc_publisher import CorenocPublisher
from app.infrastructure.db.corenoc_models import CorenocReleaseModel, CorenocPreviewModel
from app.infrastructure.db.models import WeightPackageModel
from tests.test_weight_packages import setup_package, build


@pytest.fixture
def release_setup(setup_package, monkeypatch):
    packages, payload, source, project = setup_package
    package = build(packages, payload)
    monkeypatch.setenv("CORENOC_TEST_TOKEN", "private-test-token")
    settings = CorenocSettings(enabled=True, connections=CorenocConfig.model_validate({
        "defaults": {"max_retry_attempts": 2},
        "projects": {
            "site_a": {"name": "项目 A", "base_url": "https://a.example.com", "token_env": "CORENOC_TEST_TOKEN", "platforms": ["ARM-HS3403"]},
            "site_b": {"name": "项目 B", "base_url": "https://b.example.com", "token_env": "CORENOC_TEST_TOKEN", "platforms": ["ARM-HS3403"]},
        },
    }))
    service = CorenocReleaseService(packages.session, settings, packages.settings, packages.root)
    values = ReleaseInput.model_validate({
        "targets": [{"project_key": "site_a", "platforms": ["ARM-HS3403"]}],
        "model_key": "classify_two_wheel", "model_name": "两轮车分类", "trained_date": "2026-10-31", "trained_time": "02:02:03",
    })
    return service, package, values, packages, payload, source


def confirm(service, package, values):
    draft = service.preview(package["id"], values)
    return service.confirm(package["id"], draft["preview_token"], True, "127.0.0.1", "trace-test")


def publisher(service, handler):
    factory = sessionmaker(bind=service.session.get_bind())
    return CorenocPublisher(factory, service.settings, lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs))


def receipt(request, **overrides):
    data = json.loads(request.content)
    response = {"request_id": data["request_id"], "received_at": "2026-12-06T01:00:00Z", "replayed": False,
                "inserted_count": len(data["items"]), "existing_count": 0}
    response.update(overrides)
    return httpx.Response(200, json=response)


def due(service, release_id):
    service.session.expire_all()
    record = service.session.get(CorenocReleaseModel, release_id)
    record.next_attempt_at = now() - timedelta(seconds=1)
    service.session.commit()


def test_preview_uses_package_snapshot_weights_and_beijing_time(release_setup):
    service, package, values, _, _, source = release_setup
    options = service.options(package["id"])
    assert options["entry_name"] == "twowheel.weights"
    assert (options["trained_date"], options["trained_time"]) == ("2026-10-31", "02:02:03")
    assert options["model_type"] == "classifier"
    (source / "best.om").write_bytes(b"changed source after packaging")
    draft = service.preview(package["id"], values)
    item = draft["targets"][0]["payload"]["items"][0]
    assert item["md5"] == package["model_md5"]
    assert item["entry_name"] == "twowheel.weights"
    assert set(item) == {"model_key", "model_name", "model_type", "platform", "entry_name", "md5", "trained_date", "trained_time", "ftp_path"}
    assert item["ftp_path"] is None
    assert service.history(package["id"]) == []
    with pytest.raises(ExpValidationError, match="人工"):
        service.confirm(package["id"], draft["preview_token"], False, "", "")


def test_confirm_is_idempotent_and_protects_package(release_setup):
    service, package, values, packages, payload, _ = release_setup
    draft = service.preview(package["id"], values)
    first = service.confirm(package["id"], draft["preview_token"], True, "127.0.0.1", "trace-test")
    second = service.confirm(package["id"], draft["preview_token"], True, "", "")
    third = confirm(service, package, values)
    assert first[0]["id"] == second[0]["id"] == third[0]["id"]
    assert first[0]["status"] == "queued" and first[0]["attempt_count"] == 0
    assert first[0]["confirmation"]["source_ip"] == "127.0.0.1"
    with pytest.raises(ExpConflictError, match="CORENOC"):
        build(packages, payload, overwrite=True)
    with pytest.raises(ExpConflictError, match="CORENOC"):
        packages.deletion_check(package["id"])
    assert packages.list(corenoc_status="queued")["total"] == 1
    assert packages.list(corenoc_status="unpublished")["total"] == 0


@pytest.mark.parametrize("change", ["expiry", "config", "snapshot", "archive"])
def test_stale_preview_cannot_be_confirmed(release_setup, change):
    service, package, values, _, _, _ = release_setup
    draft = service.preview(package["id"], values)
    if change == "expiry":
        service.session.get(CorenocPreviewModel, draft["preview_token"]).expires_at = now() - timedelta(seconds=1)
    elif change == "config":
        service.settings.connections.projects["site_a"].name = "Changed"
    elif change == "snapshot":
        record = service.session.get(WeightPackageModel, package["id"])
        record.snapshot_json = record.snapshot_json + " "
    else:
        Path(package["local_path"]).write_bytes(b"corrupt archive")
    service.session.commit()
    with pytest.raises(ExpConflictError):
        service.confirm(package["id"], draft["preview_token"], True, "", "")
    assert not service.history(package["id"])


def test_legacy_md5_is_computed_from_archive(release_setup):
    service, package, values, _, _, source = release_setup
    record = service.session.get(WeightPackageModel, package["id"])
    snapshot = json.loads(record.snapshot_json)
    del snapshot["model_md5"]
    record.snapshot_json = json.dumps(snapshot)
    service.session.commit()
    (source / "best.om").unlink()
    assert service.preview(package["id"], values)["targets"][0]["payload"]["items"][0]["md5"] == package["model_md5"]


def test_ftp_path_defaults_to_uploaded_package_and_is_frozen(release_setup):
    service, package, values, _, _, _ = release_setup
    record = service.session.get(WeightPackageModel, package["id"])
    record.ftp_uploaded = True
    record.ftp_path = "/Public/Software/weights/" + record.package_name
    service.session.commit()
    assert service.options(record.id)["ftp_path"] == record.ftp_path
    draft = service.preview(record.id, values)
    expected = record.ftp_path
    assert draft["targets"][0]["payload"]["items"][0]["ftp_path"] == expected
    release = service.confirm(record.id, draft["preview_token"], True, "", "")[0]
    sent = []
    def handle(request):
        sent.append(json.loads(request.content)["items"][0]["ftp_path"])
        return receipt(request)
    publisher(service, handle).tick()
    assert sent == [expected]
    assert release["confirmation"]["confirmed_ftp_path"] == expected


def test_ftp_upload_change_invalidates_preview(release_setup):
    service, package, values, _, _, _ = release_setup
    draft = service.preview(package["id"], values)
    record = service.session.get(WeightPackageModel, package["id"])
    record.ftp_uploaded = True
    record.ftp_path = "/weights/new.tgz"
    service.session.commit()
    with pytest.raises(ExpConflictError, match="已变化"):
        service.confirm(package["id"], draft["preview_token"], True, "", "")


def test_ftp_path_can_be_backfilled_but_not_replaced(release_setup):
    service, package, values, _, _, _ = release_setup
    original = confirm(service, package, values)[0]
    values = values.model_copy(update={"ftp_path": "/weights/twowheel.weights"})
    filled = confirm(service, package, values)[0]
    assert filled["request_id"] != original["request_id"]
    assert filled["payload"]["items"][0]["ftp_path"] == "/weights/twowheel.weights"
    changed = values.model_copy(update={"ftp_path": "/weights/other.weights"})
    with pytest.raises(ExpConflictError, match="不能修改"):
        service.preview(package["id"], changed)
    # Explicit null preserves the receiver's registered path, as does omission
    # for a legacy batch. Existing frozen JSON is never rewritten during retry.
    clear = values.model_copy(update={"ftp_path": None})
    assert service.preview(package["id"], clear)["targets"][0]["payload"]["items"][0]["ftp_path"] is None


@pytest.mark.parametrize("path", ["weights/model.bin", "ftp://user:password@host/weights.bin", "/weights/../model.bin", "/weights/./model.bin", "/weights/", "//host/model.bin", "/weights/model.bin?token=secret", "/weights/model.bin#fragment", "/weights/line\nmodel.bin", "/weights\\model.bin", "/" + "a" * 1024])
def test_invalid_ftp_paths_are_rejected(release_setup, path):
    _, _, values, _, _, _ = release_setup
    with pytest.raises(ValueError):
        ReleaseInput.model_validate({**values.model_dump(), "ftp_path": path})


@pytest.mark.parametrize("path", [None, "", "   "])
def test_empty_ftp_path_means_preserve_registered_path(release_setup, path):
    service, package, values, _, _, _ = release_setup
    values = ReleaseInput.model_validate({**values.model_dump(), "ftp_path": path})
    assert service.preview(package["id"], values)["targets"][0]["payload"]["items"][0]["ftp_path"] is None


def test_incompatible_platform_and_duplicate_targets_rejected(release_setup):
    service, package, values, _, _, _ = release_setup
    wrong = values.model_copy(deep=True)
    wrong.targets[0].platforms = ["ARM-TQ3588"]
    with pytest.raises(ExpValidationError, match="不匹配"):
        service.preview(package["id"], wrong)
    duplicate = values.model_copy(deep=True)
    duplicate.targets.append(duplicate.targets[0])
    with pytest.raises(ExpValidationError, match="重复"):
        service.preview(package["id"], duplicate)


def test_success_receipt_and_no_credentials_in_history(release_setup):
    service, package, values, _, _, _ = release_setup
    confirm(service, package, values)
    requests = []
    def handle(request):
        requests.append(request)
        return receipt(request)
    assert publisher(service, handle).tick()
    service.session.expire_all()
    history = service.history(package["id"])
    assert history[0]["status"] == "succeeded"
    assert history[0]["response"]["inserted_count"] == 1
    assert history[0]["attempts"][0]["http_status"] == 200
    assert requests[0].headers["Authorization"] == "Bearer private-test-token"
    assert "private-test-token" not in json.dumps(history)


def test_timeout_retry_preserves_request_id_and_body(release_setup):
    service, package, values, _, _, _ = release_setup
    release = confirm(service, package, values)[0]
    requests = []
    def handle(request):
        requests.append(bytes(request.content))
        if len(requests) == 1:
            raise httpx.ReadTimeout("remote may have committed private-test-token")
        return receipt(request, replayed=True)
    worker = publisher(service, handle)
    worker.tick()
    service.session.expire_all()
    assert service.history(package["id"])[0]["status"] == "unknown"
    # A newly constructed worker recovers the durable outbox.
    due(service, release["id"])
    publisher(service, handle).tick()
    service.session.expire_all()
    history = service.history(package["id"])[0]
    assert requests[0] == requests[1]
    assert history["request_id"] == release["request_id"] and history["response"]["replayed"]
    assert "private-test-token" not in json.dumps(history)


def test_retry_exhaustion_and_manual_resume(release_setup):
    service, package, values, _, _, _ = release_setup
    release = confirm(service, package, values)[0]
    worker = publisher(service, lambda request: httpx.Response(503, text="private-test-token"))
    worker.tick(); due(service, release["id"]); worker.tick()
    service.session.expire_all()
    row = service.history(package["id"])[0]
    assert row["status"] == "unknown" and row["next_attempt_at"] is None and row["can_retry"]
    assert not worker.tick()
    resumed = service.retry(package["id"], release["id"])
    assert resumed["request_id"] == release["request_id"] and resumed["status"] == "queued"
    publisher(service, receipt).tick()
    service.session.expire_all()
    assert service.history(package["id"])[0]["status"] == "succeeded"


def test_retry_after_and_multi_target_partial_success(release_setup):
    service, package, values, packages, _, _ = release_setup
    values.targets.append(values.targets[0].model_copy(update={"project_key": "site_b"}))
    confirm(service, package, values)
    def handle(request):
        if request.url.host == "a.example.com":
            return receipt(request)
        return httpx.Response(429, headers={"Retry-After": "120"}, json={"error": {"code": "RATE_LIMITED"}})
    worker = publisher(service, handle)
    worker.tick(); worker.tick()
    service.session.expire_all()
    rows = service.history(package["id"])
    assert {r["status"] for r in rows} == {"succeeded", "retry_wait"}
    row = next(r for r in rows if r["status"] == "retry_wait")
    assert service.session.get(CorenocReleaseModel, row["id"]).next_attempt_at >= now() + timedelta(seconds=115)
    assert not row["can_retry"]
    with pytest.raises(ExpConflictError, match="Retry-After"):
        service.retry(package["id"], row["id"])
    assert packages.list()["items"][0]["corenoc_status"] == "mixed"


@pytest.mark.parametrize("status,code", [(401, "INVALID_CREDENTIALS"), (403, "SOURCE_NOT_ALLOWED"), (409, "MODEL_METADATA_CONFLICT"), (422, "VALIDATION_ERROR")])
def test_rejection_stops_automatic_retry_and_redacts_remote_reply(release_setup, status, code):
    service, package, values, _, _, _ = release_setup
    release = confirm(service, package, values)[0]
    worker = publisher(service, lambda request: httpx.Response(status, json={"error": {"code": code, "message": "private-test-token", "item_index": 0}}))
    worker.tick()
    service.session.expire_all()
    row = service.history(package["id"])[0]
    assert row["error_code"] == code and row["next_attempt_at"] is None
    assert not worker.tick()
    assert "private-test-token" not in json.dumps(row)
    if status in (409, 422):
        with pytest.raises(ExpConflictError):
            service.retry(package["id"], release["id"])
        values.model_name = "更正后的名称"
        corrected = confirm(service, package, values)[0]
        assert corrected["request_id"] != release["request_id"]


@pytest.mark.parametrize("reason", [
    "未知字段 ftp_path",
    r"items.0.entry_name: String should match pattern '^[A-Za-z0-9][A-Za-z0-9._-]*\.bin$'",
])
def test_validation_failure_keeps_receiver_field_reason_and_redacts_credentials(release_setup, reason):
    service, package, values, _, _, _ = release_setup
    confirm(service, package, values)
    message = reason + '; Authorization: Bearer private-test-token; ftp://user:password@server/weights'
    publisher(service, lambda request: httpx.Response(422, json={"error": {
        "code": "VALIDATION_ERROR", "message": message, "item_index": 0
    }})).tick()
    service.session.expire_all()
    row = service.history(package["id"])[0]
    assert reason in row["error_message"]
    assert "第 1 项" in row["error_message"]
    assert "[REDACTED]" in row["error_message"]
    assert "private-test-token" not in json.dumps(row)
    assert "user:password" not in json.dumps(row)
    assert row["attempts"][0]["error_message"] == row["error_message"]


def test_standard_fastapi_validation_details_show_field_without_echoing_input(release_setup):
    service, package, values, _, _, _ = release_setup
    confirm(service, package, values)
    publisher(service, lambda request: httpx.Response(422, json={"detail": [{
        "loc": ["body", "items", 0, "entry_name"], "msg": "Unsupported file extension",
        "input": "private-test-token", "ctx": {"secret": "private-test-token"}
    }]})).tick()
    service.session.expire_all()
    row = service.history(package["id"])[0]
    assert "body.items.0.entry_name: Unsupported file extension" in row["error_message"]
    assert "private-test-token" not in json.dumps(row)


@pytest.mark.parametrize("overrides", [{"request_id": "wrong"}, {"inserted_count": 4}, {"received_at": "2026-12-06T01:00:00"}, {"replayed": "false"}])
def test_invalid_success_receipt_is_uncertain(release_setup, overrides):
    service, package, values, _, _, _ = release_setup
    confirm(service, package, values)
    publisher(service, lambda request: receipt(request, **overrides)).tick()
    service.session.expire_all()
    row = service.history(package["id"])[0]
    assert row["status"] == "unknown" and row["error_code"] == "INVALID_RECEIPT"


def test_configuration_change_pauses_existing_task_and_blocks_retry(release_setup):
    service, package, values, _, _, _ = release_setup
    release = confirm(service, package, values)[0]
    service.settings.connections.projects["site_a"].base_url = "https://new.example.com"
    called = []
    publisher(service, lambda request: called.append(request)).tick()
    service.session.expire_all()
    assert service.history(package["id"])[0]["status"] == "paused" and called == []
    with pytest.raises(ExpConflictError, match="地址"):
        service.retry(package["id"], release["id"])
    replacement = confirm(service, package, values)[0]
    assert replacement["request_id"] != release["request_id"]


def test_expired_lease_recovers_and_stale_worker_cannot_overwrite(release_setup):
    service, package, values, _, _, _ = release_setup
    release = confirm(service, package, values)[0]
    worker = publisher(service, receipt)
    task = worker._claim()
    assert task and worker._claim() is None
    service.session.expire_all()
    row = service.session.get(CorenocReleaseModel, release["id"])
    row.lease_until = now() - timedelta(seconds=1)
    service.session.commit()
    assert worker.tick()
    worker._finish(task, {"status": "failed", "error_code": "OLD", "error_message": "old", "response_json": None, "http_status": 500, "retry_after": None})
    service.session.expire_all()
    history = service.history(package["id"])[0]
    assert history["status"] == "succeeded" and history["attempt_count"] == 2
    assert history["attempts"][1]["error_code"] == "INTERRUPTED"


def test_no_redirect_following(release_setup):
    service, package, values, _, _, _ = release_setup
    confirm(service, package, values)
    urls = []
    def handle(request):
        urls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://other.example.com"})
    publisher(service, handle).tick()
    assert len(urls) == 1


def test_existing_identity_and_training_metadata_cannot_change(release_setup):
    service, package, values, _, _, _ = release_setup
    confirm(service, package, values)
    wrong = values.model_copy(update={"model_key": "different"})
    with pytest.raises(ExpConflictError, match="模型标识"):
        service.preview(package["id"], wrong)
    wrong = values.model_copy(update={"trained_time": "02:02:04"})
    with pytest.raises(ExpConflictError, match="训练日期和时间"):
        service.preview(package["id"], wrong)


def test_options_reuse_human_confirmed_training_time(release_setup):
    service, package, values, _, _, _ = release_setup
    values.trained_time = "03:04:05"
    values.note = "按训练日志核实并修正"
    release = confirm(service, package, values)[0]
    options = service.options(package["id"])
    assert options["trained_time"] == "03:04:05"
    assert "人工确认" in options["training_time_source"]
    assert release["confirmation"]["original_training_finished_at"].endswith("18:02:03")
    assert release["confirmation"]["confirmed_trained_time"] == "03:04:05"


def test_definite_rejection_can_be_resubmitted_after_fresh_confirmation(release_setup):
    service, package, values, _, _, _ = release_setup
    original = confirm(service, package, values)[0]
    publisher(service, lambda request: httpx.Response(409, json={"error": {"code": "MODEL_METADATA_CONFLICT"}})).tick()
    service.session.expire_all()
    first_draft = service.preview(package["id"], values)
    second_draft = service.preview(package["id"], values)
    first = service.confirm(package["id"], first_draft["preview_token"], True, "", "")[0]
    second = service.confirm(package["id"], second_draft["preview_token"], True, "", "")[0]
    assert first["request_id"] != original["request_id"]
    assert first["id"] == second["id"]


def test_http_routes_require_confirmation_and_validate_inputs(release_setup, tmp_path):
    service, package, values, _, _, _ = release_setup
    database = tmp_path / "api.db"
    with service.session.get_bind().connect() as connection:
        with sqlite3.connect(database) as destination:
            connection.connection.driver_connection.backup(destination)
    engine = create_engine("sqlite:///" + str(database), connect_args={"check_same_thread": False})
    sessions = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(router)
    install_http_error_handlers(app)
    async def dependency():
        with sessions() as session:
            yield CorenocReleaseService(session, service.settings, service.packages.settings, service.packages.root)
    app.dependency_overrides[get_service] = dependency
    app.dependency_overrides[get_container] = lambda: None
    import asyncio
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            prefix = f"/weight-packages/{package['id']}/corenoc"
            response = await client.get(prefix + "/options")
            assert response.status_code == 200 and response.json()["data"]["enabled"]
            response = await client.post(prefix + "/preview", json={**values.model_dump(), "trained_time": "25:00:00"})
            assert response.status_code == 422
            response = await client.post(prefix + "/preview", json=values.model_dump())
            assert response.status_code == 200
            token = response.json()["data"]["preview_token"]
            response = await client.post(prefix + "/releases", json={"preview_token": token, "confirmed": False})
            assert response.status_code == 400
            assert (await client.get(prefix + "/releases")).json()["data"] == []
            response = await client.post(prefix + "/releases", json={"preview_token": token, "confirmed": True})
            assert response.status_code == 200 and response.json()["data"][0]["status"] == "queued"
            release_id = response.json()["data"][0]["id"]
            response = await client.post(prefix + f"/releases/{release_id}/retry")
            assert response.status_code == 409
            delivered = asyncio.Event()
            loop = asyncio.get_running_loop()
            def handle(request):
                loop.call_soon_threadsafe(delivered.set)
                return receipt(request)
            worker = CorenocPublisher(sessions, service.settings,
                lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handle), **kwargs))
            await worker.start()
            try:
                await asyncio.wait_for(delivered.wait(), timeout=5)
            finally:
                await worker.shutdown()
            response = await client.get(prefix + "/releases")
            assert response.json()["data"][0]["status"] == "succeeded"
    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def test_config_independent_file_resolves_relative_to_app_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("CORENOC_TEST_TOKEN", "private-test-token")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    app = config_dir / "app.yaml"
    app.write_text("corenoc:\n  enabled: true\n  config_file: ./connections.yaml\n")
    (config_dir / "connections.yaml").write_text("projects:\n  site_a:\n    name: Site A\n    base_url: https://a.example.com/\n    token_env: CORENOC_TEST_TOKEN\n    platforms: [ARM-HS3403]\n")
    monkeypatch.chdir(tmp_path)
    settings = load_settings(app)
    assert settings.corenoc.connections.projects["site_a"].base_url == "https://a.example.com"
    assert "private-test-token" not in settings.model_dump_json()


def test_disabled_config_does_not_require_file_or_token(tmp_path):
    app = tmp_path / "app.yaml"
    app.write_text("corenoc:\n  enabled: false\n  config_file: absent.yaml\n")
    assert not load_settings(app).corenoc.enabled


def test_http_requires_explicit_opt_in_and_sends_to_configured_endpoint(release_setup):
    service, package, values, _, _, _ = release_setup
    config = {"name": "CORENOC", "base_url": "http://192.168.1.192:35173", "token_env": "CORENOC_TEST_TOKEN", "platforms": ["ARM-HS3403"]}
    with pytest.raises(ValueError, match="allow_http"):
        CorenocProject.model_validate(config)
    service.settings.connections.projects["site_a"] = CorenocProject.model_validate({**config, "allow_http": True})
    values.ftp_path = "/weights/test.weights"
    values.model_fields_set.add("ftp_path")
    confirm(service, package, values)
    requests = []
    def handle(request):
        requests.append(request)
        return receipt(request)
    publisher(service, handle).tick()
    assert str(requests[0].url) == "http://192.168.1.192:35173/api/integrations/model-weight-catalog/releases"
    assert requests[0].headers["Authorization"] == "Bearer private-test-token"
    assert requests[0].headers["Content-Type"] == "application/json"
    assert json.loads(requests[0].content)["items"][0]["ftp_path"] == "/weights/test.weights"


def test_environment_file_is_private_and_process_environment_takes_precedence(tmp_path, monkeypatch):
    monkeypatch.delenv("CORENOC_LOCAL_TEST_TOKEN", raising=False)
    app = tmp_path / "app.yaml"
    app.write_text("corenoc:\n  enabled: true\n  env_file: ./private.env\n")
    (tmp_path / "corenoc.yaml").write_text(json.dumps({"projects": {"site_a": {
        "name": "A", "base_url": "https://a.example.com", "token_env": "CORENOC_LOCAL_TEST_TOKEN", "platforms": ["ARM-HS3403"]}}}))
    (tmp_path / "private.env").write_text("CORENOC_LOCAL_TEST_TOKEN=file-token-only\nUNRELATED_TOKEN=not-loaded\n")
    monkeypatch.chdir(tmp_path.parent)
    settings = load_settings(app)
    assert settings.corenoc.token_for("CORENOC_LOCAL_TEST_TOKEN") == "file-token-only"
    assert settings.corenoc.token_for("UNRELATED_TOKEN") == ""
    assert "CORENOC_LOCAL_TEST_TOKEN" not in __import__("os").environ
    assert "file-token-only" not in settings.model_dump_json()
    assert "file-token-only" not in repr(settings)
    monkeypatch.setenv("CORENOC_LOCAL_TEST_TOKEN", "environment-token")
    assert settings.corenoc.token_for("CORENOC_LOCAL_TEST_TOKEN") == "environment-token"


def test_inline_token_is_used_without_environment_and_never_saved_in_snapshots(release_setup):
    service, package, values, _, _, _ = release_setup
    secret = "inline-private-token"
    original = service.settings.connections.projects["site_a"].model_dump()
    original.pop("token_env")
    original["token"] = secret
    target = CorenocProject.model_validate(original)
    service.settings.connections.projects["site_a"] = target
    reference = service.settings.credential_ref("site_a")
    assert reference == "config:site_a"
    assert service.settings.token_for(reference) == secret
    assert secret not in target.model_dump_json()
    assert secret not in repr(target)
    draft = service.preview(package["id"], values)
    stored = service.session.get(CorenocPreviewModel, draft["preview_token"])
    assert secret not in stored.snapshot_json
    release = service.confirm(package["id"], draft["preview_token"], True, "", "")[0]
    row = service.session.get(CorenocReleaseModel, release["id"])
    assert row.token_env == reference
    assert secret not in row.payload_json + row.confirmation_json
    requests = []
    def handle(request):
        requests.append(request)
        return receipt(request)
    publisher(service, handle).tick()
    service.session.expire_all()
    assert requests[0].headers["Authorization"] == "Bearer " + secret
    assert secret not in json.dumps(service.history(package["id"]))
    assert service.history(package["id"])[0]["status"] == "succeeded"


def test_inline_token_loads_from_yaml_without_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("MLOPS_CORENOC_TOKEN", raising=False)
    app = tmp_path / "app.yaml"
    app.write_text("corenoc:\n  enabled: true\n")
    (tmp_path / "corenoc.yaml").write_text(json.dumps({"projects": {"corenoc": {
        "name": "CORENOC", "base_url": "https://a.example.com", "token": "yaml-inline-secret", "platforms": ["ARM-HS3403"]}}}))
    settings = load_settings(app)
    assert settings.corenoc.env_file is None
    assert settings.corenoc.token_for("config:corenoc") == "yaml-inline-secret"
    assert "yaml-inline-secret" not in settings.model_dump_json()
    assert "yaml-inline-secret" not in repr(settings)


def test_inline_token_rotation_preserves_confirmed_batch(release_setup):
    service, package, values, _, _, _ = release_setup
    original = service.settings.connections.projects["site_a"].model_dump()
    original.pop("token_env")
    service.settings.connections.projects["site_a"] = CorenocProject.model_validate({**original, "token": "old-inline"})
    draft = service.preview(package["id"], values)
    service.settings.connections.projects["site_a"] = CorenocProject.model_validate({**original, "token": "rotated-inline"})
    service.confirm(package["id"], draft["preview_token"], True, "", "")
    headers = []
    def handle(request):
        headers.append(request.headers["Authorization"])
        return receipt(request)
    publisher(service, handle).tick()
    assert headers == ["Bearer rotated-inline"]


def test_missing_environment_file_is_reported_without_credentials(tmp_path):
    app = tmp_path / "app.yaml"
    app.write_text("corenoc:\n  enabled: true\n  env_file: ./missing.env\n")
    (tmp_path / "corenoc.yaml").write_text("projects: {}\n")
    with pytest.raises(ConfigFileParseError, match="本地环境配置"):
        load_settings(app)


@pytest.mark.parametrize("problem", ["missing_file", "missing_token", "url", "platform", "unknown_field"])
def test_enabled_config_fails_clearly_without_echoing_secrets(tmp_path, problem, monkeypatch):
    app = tmp_path / "app.yaml"
    app.write_text("corenoc:\n  enabled: true\n")
    target = {"name": "A", "base_url": "https://a.example.com", "token_env": "CORENOC_MISSING_TOKEN", "platforms": ["ARM-HS3403"]}
    monkeypatch.delenv("CORENOC_MISSING_TOKEN", raising=False)
    if problem == "url": target["base_url"] = "https://user:private-test-token@a.example.com"
    if problem == "platform": target["platforms"] = ["3403"]
    if problem == "unknown_field": target["unexpected_token"] = "private-test-token"
    if problem != "missing_file":
        (tmp_path / "corenoc.yaml").write_text(json.dumps({"projects": {"site_a": target}}))
    with pytest.raises(ConfigFileParseError) as info:
        load_settings(app)
    assert "CORENOC" in str(info.value) and "private-test-token" not in str(info.value)
