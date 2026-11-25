from pathlib import Path
from typing import Literal

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field


class ConfigBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HttpSource(ConfigBase):
    transport: Literal["http"]
    url: AnyHttpUrl
    params: dict[str, str | int | float | bool] = Field(default_factory=dict)
    timeout_s: float = Field(default=30.0, gt=0)
    follow_redirects: bool = False


class FileSource(ConfigBase):
    transport: Literal["file"]
    path: Path


class MudlarkJob(ConfigBase):
    case: str
    name: str
    source_name: str
    licence: str
    licence_url: AnyHttpUrl

    source: HttpSource | FileSource = Field(discriminator="transport")

    archive_root: Path


def load_config(path: str | Path) -> MudlarkJob:
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)

    return MudlarkJob.model_validate(data)


# def resolve_auth (later)
