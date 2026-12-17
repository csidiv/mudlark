from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from mudlark.config import FileSource, HttpSource, MudlarkJob, load_config

URL = "https://example.test/measurements"
JOBS = Path("configs/jobs/babylon")


def write_job(path, source, name="test-job"):
    data = {
        "case": "babylon-build-it-so",
        "name": name,
        "source_name": "ea-flood-monitoring",
        "licence": "OGL-UK-3.0",
        "licence_url": "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/",
        "source": source,
        "archive_root": "sandbox/archive",
    }

    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_valid_config(tmp_path):
    params = {
        "start_date": "2026-11-01",
        "end_date": "2026-11-25",
        "limit": 1000,
    }

    path = write_job(
        tmp_path / "job.yaml", {"transport": "http", "url": URL, "params": params}
    )

    job = load_config(path)

    assert isinstance(job, MudlarkJob)
    assert isinstance(job.source, HttpSource)
    assert job.case == "babylon-build-it-so"
    assert str(job.source.url) == URL
    assert job.source.timeout_s == 30.0
    assert job.source.params == params


@pytest.mark.parametrize(
    "source, location, error",
    [
        (
            {"transport": "http"},
            ("source", "http", "url"),
            "missing",
        ),
        (
            {"transport": "http", "url": URL, "typo": True},
            ("source", "http", "typo"),
            "extra_forbidden",
        ),
        (
            {"transport": "http", "url": URL, "timeout_s": -1},
            ("source", "http", "timeout_s"),
            "greater_than",
        ),
        (
            {"transport": "maybach", "url": URL},
            ("source",),
            "union_tag_invalid",
        ),
    ],
    ids=["missing-url", "unknown-field", "negative-timeout", "invalid-transport"],
)
def test_invalid_config(tmp_path, source, location, error):
    path = write_job(tmp_path / "job.yaml", source)

    with pytest.raises(ValidationError) as exc:
        load_config(path)

    errors = exc.value.errors()

    assert len(errors) == 1
    assert errors[0]["loc"] == location
    assert errors[0]["type"] == error


def test_relative_paths(tmp_path):
    path = write_job(
        tmp_path / "job.yaml", {"transport": "file", "path": "inbox/lidar-tile.tif"}
    )

    job = load_config(path)

    assert isinstance(job.source, FileSource)
    assert job.archive_root == Path("sandbox/archive")
    assert job.source.path == Path("inbox/lidar-tile.tif")


def test_independent_params(tmp_path):
    source = {"transport": "http", "url": URL}

    a = load_config(write_job(tmp_path / "a.yaml", source, "a"))
    b = load_config(write_job(tmp_path / "b.yaml", source, "b"))

    a.source.params["limit"] = 100
    assert b.source.params == {}


@pytest.mark.parametrize("name", ["orford", "snape"])
def test_existing_jobs(name):
    job = load_config(JOBS / f"{name}.yaml")

    assert isinstance(job, MudlarkJob)
    assert isinstance(job.source, HttpSource)
    assert job.case == "babylon-build-it-so"
    assert not job.archive_root.is_absolute()


@pytest.mark.parametrize("name", ("../elsewhere", "/tmp", ""))
def test_archive_name(job: MudlarkJob, name: str):
    data = job.model_dump()

    for field in ("case", "source_name"):
        with pytest.raises(ValidationError):
            MudlarkJob.model_validate({**data, field: name})
