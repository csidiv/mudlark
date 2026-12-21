from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import(
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

DEFAULT_MAX_BYTES = 256 * 1024 * 1024

type HttpMethod = Literal["GET", "POST"]
QueryValue = str | int | float | bool

ArchiveName = Annotated[
    str,
    StringConstraints(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    ),
]

type ByteLimit = Annotated[int, Field(ge=0, strict=True)]

def clean_label(value: str) -> str:
    if not value.strip() or not value.isprintable():
        raise ValueError("invalid label")

    return value

def public_url(value: AnyHttpUrl) -> AnyHttpUrl:
    if any(
        part is not None
        for part in(
            value.username,
            value.password,
            value.query,
            value.fragment,
        )
    ):
        raise ValueError("expected a public URL")

    return value

def local_name(value: str) -> str:
    clean_label(value)

    if value in {".", ".."} or any(c in value for c in "/\\\0"):
        raise ValueError("invalid local filename")

    return value

class HttpSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    transport: Literal["http"]
    url: AnyHttpUrl
    method: HttpMethod = "GET"
    params: dict[str, str | int | float | bool] = Field(default_factory=dict)
    timeout_s: float = Field(default=30.0, gt=0, allow_inf_nan=False)
    follow_redirects: bool = Field(default=False, strict=True)
    max_bytes: ByteLimit = DEFAULT_MAX_BYTES

class FileSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    transport: Literal["file"]
    path: Path
    max_bytes: ByteLimit = DEFAULT_MAX_BYTES

    @model_validator(mode="after")
    def valid_source(self) -> Self:
        local_name(self.path.name)
        return self

class MudlarkJob(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case: ArchiveName
    name: str
    source_name: ArchiveName
    licence: str
    licence_url: AnyHttpUrl
    archive_root: Path
    source: Annotated[HttpSource | FileSource, Field(discriminator="transport")]


    @field_validator("name", "licence")
    @classmethod
    def valid_label(cls, value: str) -> str:
        return clean_label(value)

    @field_validator("licence_url")
    @classmethod
    def valid_licence(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        return public_url(value)


def load_config(path: Path) -> MudlarkJob:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except(yaml.YAMLError, UnicodeError):
        raise ValueError("invalid YAML") from None

    return MudlarkJob.model_validate(data)
