from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, field_validator

HttpMethod = Literal["GET", "POST"]
QueryValue = str | int | float | bool

ArchiveName = Annotated[
    str,
    Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$"),
]


# Catch typos at load time, job is read-only once loaded.
class ConfigBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HttpSource(ConfigBase):
    transport: Literal["http"]
    url: AnyHttpUrl

    method: HttpMethod = "GET"
    params: dict[str, QueryValue] = Field(default_factory=dict)

    timeout_s: float = Field(default=30.0, gt=0)
    follow_redirects: bool = False

    # Cumulative decoded byte budget, per download.
    max_bytes: int = Field(default=1024**3, gt=0)

    @field_validator("url")
    @classmethod
    def no_userinfo(cls, v: AnyHttpUrl) -> AnyHttpUrl:
        if v.username or v.password:
            raise ValueError("credentials in url are not recorded, use HEADERS")

        return v


class FileSource(ConfigBase):
    transport: Literal["file"]
    path: Path
    max_bytes: int | None = Field(default=None, gt=0)


class MudlarkJob(ConfigBase):
    case: ArchiveName
    name: str
    source_name: ArchiveName

    licence: str
    licence_url: AnyHttpUrl

    source: HttpSource | FileSource = Field(discriminator="transport")

    archive_root: Path

    @field_validator("archive_root")
    @classmethod
    def expand_home(cls, v: Path) -> Path:
        return v.expanduser()


def load_config(path: str | Path) -> MudlarkJob:
    with Path(path).open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    return MudlarkJob.model_validate(data)
