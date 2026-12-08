"""Deployment-owned CORENOC connections with redacted credential handling."""
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, SecretStr, field_validator, model_validator


PLATFORM_MAP = {
    "3403": ("ARM-HS3403",),
    "530": ("ARM-NT530",),
    "692": ("ARM-NT692",),
    "3588": ("ARM-TQ3588", "ARM-YS3588"),
    "x86": ("X86-CentOS", "X86-Ubuntu", "X86-RedHat"),
}
PLATFORMS = {value for values in PLATFORM_MAP.values() for value in values}
RELEASE_PATH = "/api/integrations/model-weight-catalog/releases"


class StrictConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CorenocDefaults(StrictConfig):
    connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    read_timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_retry_attempts: int = Field(default=5, ge=1, le=20)


class CorenocProject(StrictConfig):
    name: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    base_url: str = Field(max_length=2048)
    token: SecretStr = Field(default=SecretStr(""), exclude=True, repr=False)
    token_env: str = Field(default="", max_length=128)
    allow_http: bool = False
    platforms: list[str] = Field(min_length=1, max_length=8)

    @field_validator("base_url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("CORENOC 地址必须为 HTTP(S)，不能包含凭据、查询参数或片段")
        # Accessing port also rejects malformed port numbers.
        parsed.port
        return value

    @model_validator(mode="after")
    def validate_transport(self):
        if self.base_url.startswith("http://") and not self.allow_http:
            raise ValueError("HTTP 地址需要显式配置 allow_http: true")
        if self.enabled and not self.token.get_secret_value().strip() and not self.token_env:
            raise ValueError("启用的 CORENOC 项目必须配置 token 或 token_env")
        return self

    @field_validator("token_env")
    @classmethod
    def validate_token_env(cls, value: str) -> str:
        if value and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            raise ValueError("token_env 必须为环境变量名称")
        return value

    @field_validator("platforms")
    @classmethod
    def validate_platforms(cls, value: list[str]) -> list[str]:
        if set(value) - PLATFORMS or len(value) != len(set(value)):
            raise ValueError("CORENOC 平台无效或重复")
        return value


class CorenocConfig(StrictConfig):
    defaults: CorenocDefaults = Field(default_factory=CorenocDefaults)
    projects: dict[str, CorenocProject] = Field(default_factory=dict)

    @field_validator("projects")
    @classmethod
    def validate_keys(cls, value: dict) -> dict:
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", key) for key in value):
            raise ValueError("CORENOC 项目标识仅支持小写字母、数字、下划线和连字符")
        return value


class CorenocSettings(StrictConfig):
    enabled: bool = False
    config_file: str = "./corenoc.yaml"
    env_file: str | None = None
    connections: CorenocConfig = Field(default_factory=CorenocConfig, exclude=True)
    _file_tokens: dict[str, SecretStr] = PrivateAttr(default_factory=dict)

    def credential_ref(self, project_key: str) -> str:
        project = self.connections.projects[project_key]
        return "config:" + project_key if project.token.get_secret_value().strip() else project.token_env

    def target_snapshot(self, project_key: str) -> dict:
        result = self.connections.projects[project_key].model_dump()
        # Persist only a stable reference, never the inline token or its hash.
        result["token_env"] = self.credential_ref(project_key)
        return result

    def token_for(self, env_name: str) -> str:
        if env_name.startswith("config:"):
            project = self.connections.projects.get(env_name[len("config:"):])
            return project.token.get_secret_value().strip() if project else ""
        value = os.environ.get(env_name)
        if value is not None:
            return value.strip()
        secret = self._file_tokens.get(env_name)
        return secret.get_secret_value().strip() if secret else ""


def load_corenoc_settings(settings: CorenocSettings, app_config_path: Path) -> None:
    if not settings.enabled:
        return
    path = Path(settings.config_file).expanduser()
    if not path.is_absolute():
        path = app_config_path.parent / path
    try:
        settings.connections = CorenocConfig.model_validate(
            yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        )
    except (OSError, yaml.YAMLError, ValueError):
        # Do not include input values: a misplaced secret may appear in YAML.
        raise ValueError(f"CORENOC 配置无法读取或校验失败: {path}") from None
    settings._file_tokens = {}
    if settings.env_file:
        env_path = Path(settings.env_file).expanduser()
        if not env_path.is_absolute():
            env_path = app_config_path.parent / env_path
        try:
            with env_path.open(encoding="utf-8") as handle:
                values = dotenv_values(stream=handle, interpolate=False)
        except OSError:
            raise ValueError(f"CORENOC 本地环境配置无法读取: {env_path}") from None
        settings._file_tokens = {
            project.token_env: SecretStr(values[project.token_env])
            for project in settings.connections.projects.values()
            if values.get(project.token_env)
        }
    for key, project in settings.connections.projects.items():
        if project.enabled and not settings.token_for(settings.credential_ref(key)):
            raise ValueError(f"CORENOC 项目 {key} 未配置 token 或有效的 token_env")
