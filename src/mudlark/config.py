from pathlib import Path
from typing import Literal

import yaml
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field


class ConfigBase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


HttpMethod = Literal["GET", "POST"]
QueryValue = str | int | float | bool


class HttpSource(ConfigBase):
    transport: Literal["http"]
    method: HttpMethod = "GET"
    url: AnyHttpUrl
    params: dict[str, QueryValue] = Field(default_factory=dict)
    # "POST", prob wats json_body field and headers field?
    timeout_s: float = Field(default=30.0, gt=0)
    follow_redirects: bool = False

    # model_validator for method semantics. body on "GET" request means nowt so JSON body plus "GET" raises ValueError, which pydantic can repkg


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
