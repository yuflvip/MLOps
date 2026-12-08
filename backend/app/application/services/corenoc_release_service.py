"""Prepare and confirm releases. No outbound HTTP occurs in request handlers."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets
import tarfile
from uuid import uuid4

from sqlalchemy import select, update

from app.api.schemas.corenoc import ReleaseInput
from app.application.services.weight_package_service import WeightPackageService, sha256
from app.domain.common.exceptions import ExpConflictError, ExpNotFoundError, ExpValidationError
from app.infrastructure.config.corenoc import PLATFORM_MAP
from app.infrastructure.db.models import ProjectModel, WeightPackageModel
from app.infrastructure.db.corenoc_models import CorenocPreviewModel, CorenocReleaseModel, CorenocAttemptModel

MODEL_TYPES = {"detection": "detector", "classification": "classifier", "segmentation": "segmenter"}
# A definite metadata rejection can be corrected; an uncertain delivery cannot.
PROTECTED_STATES = ("queued", "sending", "retry_wait", "unknown", "succeeded", "paused")


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def package_fingerprint(record):
    return fingerprint({"sha256": record.sha256, "snapshot": record.snapshot_json,
                        "name": record.package_name, "runtime": record.runtime,
                        "platform": record.platform, "family_id": record.project_id,
                        "training_finished_at": str(record.training_finished_at),
                        "ftp_path": record.ftp_path if record.ftp_uploaded else None})


def release_dict(record):
    result = {key: getattr(record, key) for key in (
        "id", "request_id", "package_id", "package_name", "package_sha256", "target_key",
        "target_name", "base_url", "status", "attempt_count", "error_code", "error_message")}
    result.update(payload=json.loads(record.payload_json), confirmation=json.loads(record.confirmation_json),
                  response=json.loads(record.response_json) if record.response_json else None,
                  created_at=iso(record.created_at), updated_at=iso(record.updated_at),
                  next_attempt_at=iso(record.next_attempt_at),
                  can_retry=record.status == "paused" or (
                      record.status in {"unknown", "retry_wait"} and record.next_attempt_at is None))
    return result


class CorenocReleaseService:
    def __init__(self, session, settings, packaging_settings, storage_root):
        self.session = session
        self.settings = settings
        self.packages = WeightPackageService(session, packaging_settings, storage_root)

    def _enabled(self):
        if not self.settings.enabled:
            raise ExpValidationError("CORENOC 发布未启用，请配置独立的 corenoc.yaml 并重启后端")

    def _package(self, package_id):
        return self.packages._record(package_id)

    def _target(self, key):
        target = self.settings.connections.projects.get(key)
        if not target or not target.enabled:
            raise ExpValidationError("CORENOC 目标项目不存在或已停用: " + key)
        return target

    def options(self, package_id):
        record = self._package(package_id)
        project = self.session.get(ProjectModel, record.project_id)
        snapshot = json.loads(record.snapshot_json)
        finished = record.training_finished_at
        if finished:
            finished = finished.replace(tzinfo=timezone.utc) if finished.tzinfo is None else finished
            finished = finished.astimezone(timezone(timedelta(hours=8)))
        previous = self.session.scalar(select(CorenocReleaseModel).where(
            CorenocReleaseModel.family_id == record.project_id,
            CorenocReleaseModel.status.in_(PROTECTED_STATES)
        ).order_by(CorenocReleaseModel.id.desc()).limit(1))
        previous_item = json.loads(previous.payload_json)["items"][0] if previous else {}
        confirmed_time = previous_item if previous_item.get("md5") == snapshot.get("model_md5") else {}
        candidates = set(PLATFORM_MAP.get(record.platform, ()))
        return {
            "enabled": self.settings.enabled,
            "reason": "" if candidates else "当前协议尚未定义此权重包平台，暂不能发布",
            "model_key": previous_item.get("model_key", record.project_key),
            "model_name": previous_item.get("model_name", project.name if project else record.project_key),
            "model_type": MODEL_TYPES.get(record.model_type, "other"),
            "entry_name": snapshot.get("config", {}).get("model_links", {}).get(record.runtime, ""),
            "ftp_path": record.ftp_path if record.ftp_uploaded else None,
            "trained_date": confirmed_time.get("trained_date", finished.strftime("%Y-%m-%d") if finished else ""),
            "trained_time": confirmed_time.get("trained_time", finished.strftime("%H:%M:%S") if finished else ""),
            "training_time_source": "沿用该权重此前人工确认的训练时间，请核实实际训练时间" if confirmed_time else
                "打包快照中的 results.png 文件时间，发布前请核实实际训练时间",
            "targets": [{"project_key": key, "name": target.name, "base_url": target.base_url,
                         "platforms": [p for p in target.platforms if p in candidates]}
                        for key, target in self.settings.connections.projects.items()
                        if self.settings.enabled and target.enabled and candidates.intersection(target.platforms)]
        }

    def _verify_archive(self, record):
        path, _ = self.packages.download(record.id)
        if sha256(path) != record.sha256:
            raise ExpConflictError("权重包校验失败，压缩包与打包记录不一致")
        snapshot = json.loads(record.snapshot_json)
        filename = snapshot.get("model_filename", "")
        if not filename or "/" in filename or "\\" in filename or filename in {".", ".."}:
            raise ExpValidationError("权重包缺少有效的模型文件快照，需重新打包")
        member_name = record.package_name[:-4] + "/" + filename
        digest = hashlib.md5()
        try:
            with tarfile.open(path, "r:gz") as archive:
                matches = [member for member in archive.getmembers() if member.name == member_name]
                if len(matches) != 1 or not matches[0].isfile():
                    raise ExpValidationError("压缩包内模型文件缺失、重复或类型不正确")
                with archive.extractfile(matches[0]) as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
        except (tarfile.TarError, OSError):
            raise ExpValidationError("无法读取权重压缩包") from None
        md5 = digest.hexdigest()
        if snapshot.get("model_md5") and snapshot["model_md5"].lower() != md5:
            raise ExpConflictError("包内模型 MD5 与打包快照不一致")
        return snapshot, md5

    def _validate_identity(self, record, items, target_key):
        # Retain one stable identity across platforms and prevent local entry collisions.
        rows = self.session.scalars(select(CorenocReleaseModel).where(
            CorenocReleaseModel.status.in_(PROTECTED_STATES)))
        for prior in rows:
            old_items = json.loads(prior.payload_json)["items"]
            for item in items:
                for old in old_items:
                    if prior.family_id == record.project_id and any(
                        old[key] != item[key] for key in ("model_key", "model_name", "model_type")
                    ):
                        raise ExpConflictError("该模型族已有已确认的模型标识、名称或类型，请保持一致")
                    if prior.target_key != target_key:
                        continue
                    if old["model_key"] == item["model_key"] and any(
                        old[key] != item[key] for key in ("model_name", "model_type")
                    ):
                        raise ExpConflictError("该目标项目中的模型名称或类型与已有发布不一致")
                    if old["platform"] != item["platform"]:
                        continue
                    if old["entry_name"] == item["entry_name"] and old["model_key"] != item["model_key"]:
                        raise ExpConflictError("该目标平台的入口名已属于其他模型")
                    if old["model_key"] == item["model_key"]:
                        if old["entry_name"] != item["entry_name"]:
                            raise ExpConflictError("同一模型和平台的入口名必须保持一致")
                        if old["md5"] == item["md5"] and any(
                            old[key] != item[key] for key in ("trained_date", "trained_time")
                        ):
                            raise ExpConflictError("同一权重的训练日期和时间必须保持一致")
                        if (old["md5"] == item["md5"] and old.get("ftp_path") and item.get("ftp_path")
                                and old["ftp_path"] != item["ftp_path"]):
                            raise ExpConflictError("同一权重已登记的 FTP 发布路径不能修改；仅允许补填原先的空路径")

    def _ftp_path(self, record, values):
        if "ftp_path" in values.model_fields_set:
            return values.ftp_path
        path = record.ftp_path if record.ftp_uploaded else None
        try:
            if path and len(path) > 1024:
                raise ValueError("path too long")
            return ReleaseInput.valid_ftp_path(path)
        except ValueError:
            raise ExpValidationError("权重包的 FTP 发布路径无效，请核对后重新预览") from None

    def preview(self, package_id, values: ReleaseInput):
        self._enabled()
        record = self._package(package_id)
        with self.packages._lock(record.package_name):
            self.session.refresh(record)
            snapshot, md5 = self._verify_archive(record)
            ftp_path = self._ftp_path(record, values)
            entry = snapshot.get("config", {}).get("model_links", {}).get(record.runtime, "")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", entry) or not entry.endswith((".bin", ".weights")):
                raise ExpValidationError("设备入口名须为合法的 .bin 或 .weights 文件名")
            candidates = set(PLATFORM_MAP.get(record.platform, ()))
            targets, seen = [], set()
            for selection in values.targets:
                if selection.project_key in seen:
                    raise ExpValidationError("不能重复选择目标项目")
                seen.add(selection.project_key)
                target = self._target(selection.project_key)
                if set(selection.platforms) - (candidates & set(target.platforms)):
                    raise ExpValidationError("所选平台与权重包或目标项目不匹配")
                items = [dict(model_key=values.model_key, model_name=values.model_name,
                              model_type=MODEL_TYPES.get(record.model_type, "other"), platform=platform,
                              entry_name=entry, md5=md5, trained_date=values.trained_date,
                              trained_time=values.trained_time, ftp_path=ftp_path) for platform in selection.platforms]
                self._validate_identity(record, items, selection.project_key)
                payload = {"request_id": "release_" + uuid4().hex, "items": items}
                if not 1 <= len(items) <= 200 or len(canonical(payload).encode()) > 256 * 1024:
                    raise ExpValidationError("发布批次超过协议大小限制，请拆分项目或平台后重新预览")
                target_config = self.settings.target_snapshot(selection.project_key)
                frozen_target = {"key": selection.project_key, "config": target_config, "payload": payload}
                frozen_target["dedupe_key"] = self._dedupe(record, frozen_target)
                # A definite rejection may be corrected at the receiver as well.
                # A fresh manual preview can then create a new request ID with
                # the same items; concurrent previews still share one dedupe key.
                prior_rows = self.session.scalars(select(CorenocReleaseModel).where(
                    CorenocReleaseModel.package_id == record.id,
                    CorenocReleaseModel.package_sha256 == record.sha256,
                    CorenocReleaseModel.target_key == selection.project_key,
                    CorenocReleaseModel.base_url == target.base_url,
                    CorenocReleaseModel.token_env == target_config["token_env"],
                ).order_by(CorenocReleaseModel.id.desc()))
                for prior in prior_rows:
                    if json.loads(prior.payload_json)["items"] == items:
                        frozen_target["dedupe_key"] = fingerprint({
                            "base": frozen_target["dedupe_key"], "rejected_request": prior.request_id
                        }) if prior.status == "failed" else prior.dedupe_key
                        break
                targets.append(frozen_target)
            frozen = {"package_fingerprint": package_fingerprint(record), "targets": targets,
                      "input": values.model_dump(), "training_time_source": str(record.training_finished_at),
                      "package_name": record.package_name}
            draft = CorenocPreviewModel(token=secrets.token_hex(32), package_id=package_id,
                package_sha256=record.sha256, snapshot_json=canonical(frozen), expires_at=now() + timedelta(minutes=15))
            self.session.add(draft)
            self.session.commit()
            return {"preview_token": draft.token, "expires_at": iso(draft.expires_at),
                    "package_name": record.package_name, "package_sha256": record.sha256,
                    "targets": [{"project_key": t["key"], "name": t["config"]["name"],
                                 "base_url": t["config"]["base_url"], "payload": t["payload"]} for t in targets]}

    def confirm(self, package_id, token, confirmed, source_ip, trace_id):
        if not confirmed:
            raise ExpValidationError("请先人工核对并确认发布内容")
        self._enabled()
        record = self._package(package_id)
        with self.packages._lock(record.package_name):
            draft = self.session.get(CorenocPreviewModel, token, populate_existing=True)
            if not draft or draft.package_id != package_id:
                raise ExpNotFoundError("发布预览不存在")
            frozen = json.loads(draft.snapshot_json)
            if draft.confirmed_at:
                return self._confirmed_releases(frozen, record)
            if draft.expires_at < now():
                raise ExpConflictError("发布预览已过期，请重新预览并确认")
            self.session.refresh(record)
            if frozen["package_fingerprint"] != package_fingerprint(record):
                raise ExpConflictError("权重包已变化，请重新预览并确认")
            self._verify_archive(record)
            for target in frozen["targets"]:
                self._target(target["key"])
                if self.settings.target_snapshot(target["key"]) != target["config"]:
                    raise ExpConflictError("CORENOC 目标配置已变化，请重新预览并确认")
                self._validate_identity(record, target["payload"]["items"], target["key"])
            timestamp = now()
            for target in frozen["targets"]:
                dedupe = self._dedupe(record, target)
                existing = self.session.scalar(select(CorenocReleaseModel).where(CorenocReleaseModel.dedupe_key == dedupe))
                if existing:
                    continue
                self.session.add(CorenocReleaseModel(
                    preview_token=token, request_id=target["payload"]["request_id"], dedupe_key=dedupe,
                    package_id=record.id, family_id=record.project_id, package_name=record.package_name,
                    package_sha256=record.sha256, target_key=target["key"], target_name=target["config"]["name"],
                    base_url=target["config"]["base_url"], token_env=target["config"]["token_env"],
                    payload_json=canonical(target["payload"]),
                    confirmation_json=canonical({"confirmed": True, "source_ip": source_ip,
                        "trace_id": trace_id, "note": frozen["input"]["note"],
                        "original_training_finished_at": frozen["training_time_source"],
                        "confirmed_ftp_path": target["payload"]["items"][0].get("ftp_path"),
                        "confirmed_trained_date": frozen["input"]["trained_date"],
                        "confirmed_trained_time": frozen["input"]["trained_time"]}),
                    status="queued", attempt_count=0, cycle_attempts=0,
                    next_attempt_at=timestamp, created_at=timestamp, updated_at=timestamp))
            draft.confirmed_at = timestamp
            self.session.commit()
            return self._confirmed_releases(frozen, record)

    def _dedupe(self, record, target):
        if "dedupe_key" in target:
            return target["dedupe_key"]
        return fingerprint({"package_id": record.id, "sha256": record.sha256, "target": target["key"],
                            "base_url": target["config"]["base_url"], "token_env": target["config"]["token_env"],
                            "items": target["payload"]["items"]})

    def _confirmed_releases(self, frozen, record):
        keys = [self._dedupe(record, t) for t in frozen["targets"]]
        return [release_dict(r) for r in self.session.scalars(select(CorenocReleaseModel).where(
            CorenocReleaseModel.dedupe_key.in_(keys)).order_by(CorenocReleaseModel.id))]

    def history(self, package_id):
        rows = list(self.session.scalars(select(CorenocReleaseModel).where(
            CorenocReleaseModel.package_id == package_id).order_by(CorenocReleaseModel.id.desc())))
        attempts = list(self.session.scalars(select(CorenocAttemptModel).where(
            CorenocAttemptModel.release_id.in_([r.id for r in rows])).order_by(CorenocAttemptModel.id.desc()))) if rows else []
        result = []
        for row in rows:
            value = release_dict(row)
            value["attempts"] = [{"attempt_number": a.attempt_number, "started_at": iso(a.started_at),
                "finished_at": iso(a.finished_at), "http_status": a.http_status,
                "error_code": a.error_code, "error_message": a.error_message} for a in attempts if a.release_id == row.id]
            result.append(value)
        return result

    def retry(self, package_id, release_id):
        self._enabled()
        release = self.session.get(CorenocReleaseModel, release_id)
        if not release or release.package_id != package_id:
            raise ExpNotFoundError("发布记录不存在")
        if release.status in {"unknown", "retry_wait"} and release.next_attempt_at is not None:
            raise ExpConflictError("任务已安排自动重试，请等待下次发送，不能提前绕过 Retry-After")
        target = self._target(release.target_key)
        if target.base_url != release.base_url or self.settings.credential_ref(release.target_key) != release.token_env:
            raise ExpConflictError("目标地址或集成身份已变化，禁止将旧批次改投新地址，请重新预览确认")
        if release.base_url.startswith("http://") and not target.allow_http:
            raise ExpConflictError("目标项目已关闭 HTTP 发布，请核对配置后重新预览确认")
        platforms = {item["platform"] for item in json.loads(release.payload_json)["items"]}
        if platforms - set(target.platforms):
            raise ExpConflictError("目标平台配置已变化，请重新预览确认")
        changed = self.session.execute(update(CorenocReleaseModel).where(
            CorenocReleaseModel.id == release_id,
            CorenocReleaseModel.status.in_(("unknown", "retry_wait", "paused"))
        ).values(status="queued", cycle_attempts=0, next_attempt_at=now(), updated_at=now())).rowcount
        self.session.commit()
        if not changed:
            raise ExpConflictError("当前发布状态不能重试；字段错误需修正后创建新批次")
        self.session.refresh(release)
        return release_dict(release)
