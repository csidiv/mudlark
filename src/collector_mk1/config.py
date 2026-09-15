# "turn external files into validated typed objects"
from pydantic import (
    BaseModel,
    Field,
)

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict()
    pass


settings = Settings()


class ApiSelectorConfig(BaseModel):
    name: str
    base_url: str
    selector_type: str
    licence_name: str | None = None
    params: dict[str, str | int | float | bool] = Field(default_factory=dict)
    # key_env: str | None = Field(default=None, repr=False)
    # auth: AuthConfig | None = None


class TimeFieldConfig(BaseModel):
    source_field: str


class ProvenanceConfig(BaseModel):
    observed_at: TimeFieldConfig | None = None
    published_at: TimeFieldConfig | None = None
    licence: str | None = None


class CollectorConfig(BaseModel):
    case: str
    source: ApiSelectorConfig

    area_of_study: dict
    stations: list[dict]
    storage: dict
    endpoints: dict
    provenance: ProvenanceConfig
    collection_test: dict


# class HtmlSelectorConfig(BaseModel):
# class JsSelectorConfig(BaseModel):
# class FileSelectorConfig(BaseModel):

# CONFIG_MODELS: dict[str, type[BaseModel]] = {
# "api": ApiSelectorConfig,
# "html": HtmlSelectorConfig,
# "js": JsSelector,
# "file": FileSelector,
# "stac_raster": StacRasterSelectorConfig,
# }

from pathlib import Path
import yaml

file_path = Path("configs/yamls/babylon-ea-flood-monitoring.yaml")


# YAML ->  validated typed model. Fail loudly at the boundary - look at the blogs
#  ↪ with selector_type, validate, return typed obj


def load_config(file_path: str) -> CollectorConfig:
    with open(file_path, "r") as f:
        data = yaml.safe_load(f)

    if not isinstance(data, dict):
        raise ValueError("Config root must be a mapping")

    return CollectorConfig.model_validate(data)


# def resolve_auth
# Selectors never touch .env; auth resolution centralised here
# take config
#  ↪ -> pull named secret from settings, return headers dict)
