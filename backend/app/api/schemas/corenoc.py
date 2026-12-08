from datetime import date, time
import re

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator


class TargetSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_key: str = Field(min_length=1, max_length=64)
    platforms: list[str] = Field(min_length=1, max_length=8)

    @field_validator("platforms")
    @classmethod
    def unique_platforms(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)):
            raise ValueError("不能重复选择平台")
        return sorted(values)


class ReleaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    targets: list[TargetSelection] = Field(min_length=1, max_length=100)
    model_key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    model_name: str = Field(min_length=1, max_length=100)
    trained_date: str
    trained_time: str
    ftp_path: str | None = Field(default=None, max_length=1024)
    note: str = Field(default="", max_length=1000)

    @field_validator("ftp_path")
    @classmethod
    def valid_ftp_path(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        parts = value.split("/")
        if (not value.startswith("/") or value.startswith("//") or value.endswith("/")
                or any(part in {".", ".."} for part in parts)
                or any(char in value for char in ("\\", "?", "#"))
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("FTP 发布路径须为以 / 开头、含文件名的绝对路径，不能包含 URL、查询参数或目录跳转")
        return value

    @field_validator("trained_date")
    @classmethod
    def valid_date(cls, value: str) -> str:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("日期须为 YYYY-MM-DD")
        date.fromisoformat(value)
        return value

    @field_validator("trained_time")
    @classmethod
    def valid_time(cls, value: str) -> str:
        if not re.fullmatch(r"\d{2}:\d{2}:\d{2}", value):
            raise ValueError("训练时间须为 HH:mm:ss")
        time.fromisoformat(value)
        return value


class ReleaseConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_token: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: StrictBool
