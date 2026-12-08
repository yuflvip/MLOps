"""A durable outbox worker with database leases and protocol-preserving retries."""
import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import logging
import re
import time
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field, StrictBool, StrictInt, ValidationError
from sqlalchemy import and_, or_, select, update

from app.application.services.corenoc_release_service import canonical, now
from app.infrastructure.config.corenoc import RELEASE_PATH
from app.infrastructure.db.corenoc_models import CorenocAttemptModel, CorenocReleaseModel

logger = logging.getLogger(__name__)

ERROR_MESSAGES = {
    "INVALID_CREDENTIALS": "令牌无效，请检查目标项目令牌后重试",
    "SOURCE_NOT_ALLOWED": "目标项目未允许此集成身份，请检查接收端配置",
    "REQUEST_PAYLOAD_CONFLICT": "请求 ID 对应的内容冲突，请核对批次",
    "MODEL_METADATA_CONFLICT": "模型名称、类型或入口归属冲突，请核对后重新预览确认",
    "RELEASE_METADATA_CONFLICT": "已登记权重的训练日期、时间或 FTP 发布路径冲突，请核对后重新预览确认",
    "PAYLOAD_TOO_LARGE": "请求过大，请减少平台并拆成新批次",
    "UNSUPPORTED_MEDIA_TYPE": "接收端未接受 JSON 请求，请检查接口协议",
    "VALIDATION_ERROR": "接收端字段校验失败，请核对后重新预览确认",
    "RATE_LIMITED": "接收端限流，等待重试",
    "TEMPORARY_FAILURE": "接收端暂时不可用，等待重试",
}


class Receipt(BaseModel):
    request_id: str
    received_at: datetime
    replayed: StrictBool
    inserted_count: StrictInt = Field(ge=0)
    existing_count: StrictInt = Field(ge=0)


class CorenocPublisher:
    def __init__(self, session_factory, settings, client_factory=None):
        self.session_factory = session_factory
        self.settings = settings
        self.client_factory = client_factory or httpx.Client
        self._task = None
        self._stop = None

    async def start(self):
        if self.settings.enabled:
            self._stop = asyncio.Event()
            self._task = asyncio.create_task(self._run())

    async def shutdown(self):
        if self._task:
            self._stop.set()
            await self._task
            self._task = None

    async def _run(self):
        while not self._stop.is_set():
            try:
                worked = await asyncio.to_thread(self.tick)
            except Exception:
                # Exception text can contain remote responses or connection secrets.
                logger.error("CORENOC worker iteration failed; durable tasks retained")
                worked = False
            if not worked:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=3)
                except asyncio.TimeoutError:
                    pass

    def _claim(self):
        timestamp = now()
        due = or_(
            and_(CorenocReleaseModel.status.in_(("queued", "retry_wait", "unknown")),
                 CorenocReleaseModel.next_attempt_at <= timestamp),
            and_(CorenocReleaseModel.status == "sending", CorenocReleaseModel.lease_until <= timestamp),
        )
        with self.session_factory() as session:
            row = session.scalar(select(CorenocReleaseModel).where(due).order_by(CorenocReleaseModel.id).limit(1))
            if row is None:
                return None
            defaults = self.settings.connections.defaults
            lease = uuid4().hex
            changed = session.execute(update(CorenocReleaseModel).where(
                CorenocReleaseModel.id == row.id, due
            ).values(status="sending", lease_token=lease,
                     lease_until=timestamp + timedelta(seconds=2 * (defaults.read_timeout_seconds + defaults.connect_timeout_seconds) + 60),
                     updated_at=timestamp), execution_options={"synchronize_session": False}).rowcount
            if not changed:
                session.rollback()
                return None
            session.refresh(row)
            session.execute(update(CorenocAttemptModel).where(
                CorenocAttemptModel.release_id == row.id, CorenocAttemptModel.finished_at.is_(None)
            ).values(finished_at=timestamp, error_code="INTERRUPTED", error_message="发送过程被中断，使用原批次确认结果"))
            target = self.settings.connections.projects.get(row.target_key)
            payload = json.loads(row.payload_json)
            reason = None
            if not target or not target.enabled:
                reason = "目标项目已停用，任务已暂停"
            elif target.base_url != row.base_url or self.settings.credential_ref(row.target_key) != row.token_env:
                reason = "目标地址或集成身份已变化，需重新预览确认"
            elif row.base_url.startswith("http://") and not target.allow_http:
                reason = "目标项目已关闭 HTTP 发布，任务已暂停"
            elif {item["platform"] for item in payload["items"]} - set(target.platforms):
                reason = "目标平台配置已变化，需重新预览确认"
            elif not self.settings.token_for(row.token_env):
                reason = "目标项目令牌未配置，请配置后重试"
            if reason or row.cycle_attempts >= defaults.max_retry_attempts:
                row.status = "paused" if reason else "unknown"
                row.error_code = "CONFIG_CHANGED" if reason else "RETRY_EXHAUSTED"
                row.error_message = reason or "自动重试次数已用尽，可人工继续重试原批次"
                row.next_attempt_at = row.lease_until = row.lease_token = None
                session.commit()
                return {"skipped": True}
            row.attempt_count += 1
            row.cycle_attempts += 1
            row.next_attempt_at = None
            attempt = CorenocAttemptModel(release_id=row.id, attempt_number=row.attempt_count, started_at=timestamp)
            session.add(attempt)
            session.commit()
            return {"id": row.id, "lease": lease, "attempt_id": attempt.id,
                    "cycle_attempts": row.cycle_attempts, "base_url": row.base_url,
                    "token_env": row.token_env, "payload_json": row.payload_json}

    def tick(self):
        if not self.settings.enabled:
            return False
        task = self._claim()
        if task is None:
            return False
        if task.get("skipped"):
            return True
        defaults = self.settings.connections.defaults
        outcome = {"status": "unknown", "error_code": "NETWORK_ERROR",
                   "error_message": "连接中断或超时，接收结果待确认，将沿用原批次重试",
                   "http_status": None, "response_json": None, "retry_after": None}
        started = time.monotonic()
        credential = self.settings.token_for(task["token_env"])
        try:
            with self.client_factory(
                timeout=httpx.Timeout(defaults.read_timeout_seconds, connect=defaults.connect_timeout_seconds),
                follow_redirects=False, trust_env=False,
            ) as client:
                # Never follow redirects carrying the integration bearer token.
                with client.stream("POST", task["base_url"] + RELEASE_PATH,
                    headers={"Authorization": "Bearer " + credential,
                             "Content-Type": "application/json"},
                    content=task["payload_json"].encode("utf-8")) as response:
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > 64 * 1024 or time.monotonic() - started > defaults.read_timeout_seconds + defaults.connect_timeout_seconds + 5:
                            raise ValueError("response limits exceeded")
                    outcome = self._response(task, response, bytes(body), credential)
        except (httpx.HTTPError, ValueError, OSError):
            pass
        self._finish(task, outcome)
        return True

    def _remote_error_detail(self, content, credential):
        if not isinstance(content, dict):
            return ""
        error = content.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        if not isinstance(message, str):
            # FastAPI's standard 422 shape. Never include its raw `input` or ctx.
            details = content.get("detail")
            messages = []
            if isinstance(details, list):
                for detail in details[:3]:
                    if not isinstance(detail, dict) or not isinstance(detail.get("msg"), str):
                        continue
                    location = detail.get("loc", [])
                    path = ".".join(str(part) for part in location if (
                        type(part) is int or isinstance(part, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", part)
                    )) if isinstance(location, list) else ""
                    messages.append((path + ": " if path else "") + detail["msg"])
            message = "; ".join(messages)
        if not message:
            return ""
        secrets = [credential] + [self.settings.token_for(self.settings.credential_ref(key))
                                  for key in self.settings.connections.projects]
        for secret in sorted(set(secrets), key=len, reverse=True):
            if secret:
                message = message.replace(secret, "[REDACTED]")
        message = re.sub(r"(?i)\bBearer\s+[^\s,;\"'<>]+", "Bearer [REDACTED]", message)
        message = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)[^/@\s]+@", r"\1[REDACTED]@", message)
        message = re.sub(r"(?i)(\b(?:token|password|secret|authorization)\b[\"']?\s*[:=]\s*)[\"']?[^\s,;\"'<>]+", r"\1[REDACTED]", message)
        return " ".join(message.split())[:512]

    def _response(self, task, response, body, credential=""):
        code = response.status_code
        result = {"status": "failed", "error_code": "HTTP_ERROR", "error_message": "接收端拒绝请求，请检查接口与发布字段",
                  "http_status": code, "response_json": None, "retry_after": None}
        try:
            content = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            content = {}
        if code == 200:
            try:
                receipt = Receipt.model_validate(content)
                payload = json.loads(task["payload_json"])
                if (receipt.request_id != payload["request_id"] or receipt.received_at.tzinfo is None
                    or receipt.inserted_count + receipt.existing_count != len(payload["items"])):
                    raise ValueError("mismatched receipt")
                result.update(status="succeeded", error_code=None, error_message=None,
                              response_json=canonical(receipt.model_dump(mode="json")))
            except (ValidationError, ValueError):
                result.update(status="unknown", error_code="INVALID_RECEIPT", error_message="成功回执格式或批次不匹配，接收结果待确认")
            return result
        error = content.get("error", {}) if isinstance(content, dict) else {}
        remote_code = error.get("code") if isinstance(error, dict) else None
        # Retain actionable validation messages after redaction; never raw replies.
        fallback = {401: "INVALID_CREDENTIALS", 403: "SOURCE_NOT_ALLOWED", 413: "PAYLOAD_TOO_LARGE",
                    415: "UNSUPPORTED_MEDIA_TYPE", 422: "VALIDATION_ERROR", 429: "RATE_LIMITED"}.get(code)
        error_code = remote_code if isinstance(remote_code, str) and remote_code in ERROR_MESSAGES else fallback
        if error_code:
            result.update(error_code=error_code, error_message=ERROR_MESSAGES[error_code])
            detail = self._remote_error_detail(content, credential)
            if detail:
                result["error_message"] += "；接收端：" + detail
            index = error.get("item_index") if isinstance(error, dict) else None
            if type(index) is int and 0 <= index < len(json.loads(task["payload_json"])["items"]):
                result["error_message"] += f"（第 {index + 1} 项）"
        if code == 429 or code == 408 or 500 <= code <= 599:
            # A 5xx response may follow a successful commit in an upstream service.
            result["status"] = "retry_wait" if code == 429 else "unknown"
            if code != 429:
                result.update(error_code="TEMPORARY_FAILURE", error_message="接收端暂时不可用，接收结果待确认，将沿用原批次重试")
            result["retry_after"] = self._retry_after(response.headers.get("Retry-After"))
        elif code in (401, 403):
            result["status"] = "paused"
        return result

    @staticmethod
    def _retry_after(value):
        if not value:
            return None
        try:
            if value.strip().isdigit():
                return int(value.strip())
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(0, int((parsed - datetime.now(timezone.utc)).total_seconds()))
        except (ValueError, TypeError, OverflowError):
            return None

    def _finish(self, task, outcome):
        timestamp = now()
        with self.session_factory() as session:
            owned = session.execute(update(CorenocReleaseModel).where(
                CorenocReleaseModel.id == task["id"], CorenocReleaseModel.lease_token == task["lease"]
            ).values(updated_at=timestamp)).rowcount
            if not owned:
                session.rollback()
                return
            row = session.get(CorenocReleaseModel, task["id"])
            row.status = outcome["status"]
            row.error_code, row.error_message = outcome["error_code"], outcome["error_message"]
            row.response_json = outcome["response_json"]
            row.updated_at = timestamp
            row.lease_token = row.lease_until = row.next_attempt_at = None
            if row.status in ("unknown", "retry_wait"):
                if task["cycle_attempts"] < self.settings.connections.defaults.max_retry_attempts:
                    delay = max(outcome["retry_after"] or 0, min(3600, 5 * 2 ** (task["cycle_attempts"] - 1)))
                    # Extremely distant Retry-After is represented by the largest datetime.
                    delay = min(delay, int((datetime.max - timestamp).total_seconds()) - 1)
                    row.next_attempt_at = timestamp + timedelta(seconds=delay)
                else:
                    row.error_message += "；自动重试已用尽，可人工继续重试"
            attempt = session.get(CorenocAttemptModel, task["attempt_id"])
            attempt.finished_at = timestamp
            attempt.http_status = outcome["http_status"]
            attempt.error_code, attempt.error_message = outcome["error_code"], outcome["error_message"]
            session.commit()
