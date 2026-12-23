from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from mudlark.config import (
    DEFAULT_MAX_BYTES,
    FileSource,
    HttpSource,
    MudlarkJob,
    load_config,
)

URL = "https://example.test/measurements"
EXAMPLES = Path("examples")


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
        tmp_path / "job.yaml",
        {
            "transport": "http",
            "url": URL,
            "params": params,
        },
    )

    job = load_config(path)

    assert isinstance(job, MudlarkJob)
    assert isinstance(job.source, HttpSource)
    assert job.case == "babylon-build-it-so"
    assert job.name == "test-job"
    assert job.source_name == "ea-flood-monitoring"
    assert job.licence == "OGL-UK-3.0"
    assert str(job.source.url) == URL
    assert job.source.method == "GET"
    assert job.source.timeout_s == 30.0
    assert job.source.follow_redirects is False
    assert job.source.max_bytes == DEFAULT_MAX_BYTES
    assert job.source.params == params


def test_file_config(tmp_path):
    path = write_job(
        tmp_path / "job.yaml",
        {
            "transport": "file",
            "path": "inbox/delivery.zip",
        },
        name="epochA/delivery.zip",
    )

    job = load_config(path)

    assert isinstance(job, MudlarkJob)
    assert isinstance(job.source, FileSource)
    assert job.name == "epochA/delivery.zip"
    assert job.source.path == Path("inbox/delivery.zip")
    assert job.source.max_bytes == DEFAULT_MAX_BYTES


def test_http_overrides(tmp_path):
    path = write_job(
        tmp_path / "job.yaml",
        {
            "transport": "http",
            "url": URL,
            "method": "POST",
            "timeout_s": 10.0,
            "follow_redirects": True,
            "max_bytes": 4096,
        },
    )

    job = load_config(path)

    assert isinstance(job.source, HttpSource)
    assert job.source.method == "POST"
    assert job.source.timeout_s == 10.0
    assert job.source.follow_redirects is True
    assert job.source.max_bytes == 4096


@pytest.mark.parametrize(
    ("source", "location", "error"),
    (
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
            {"transport": "http", "url": URL, "timeout_s": 0},
            ("source", "http", "timeout_s"),
            "greater_than",
        ),
        (
            {"transport": "http", "url": URL, "method": "DELETE"},
            ("source", "http", "method"),
            "literal_error",
        ),
        (
            {"transport": "http", "url": URL, "path": "delivery.zip"},
            ("source", "http", "path"),
            "extra_forbidden",
        ),
        (
            {"transport": "file"},
            ("source", "file", "path"),
            "missing",
        ),
        (
            {"transport": "file", "path": "delivery.zip", "url": URL},
            ("source", "file", "url"),
            "extra_forbidden",
        ),
        (
            {"transport": "file", "path": "delivery.zip", "method": "GET"},
            ("source", "file", "method"),
            "extra_forbidden",
        ),
        (
            {"transport": "maybach", "url": URL},
            ("source",),
            "union_tag_invalid",
        ),
        (
            {"url": URL},
            ("source",),
            "union_tag_not_found",
        ),
    ),
    ids=(
        "missing-url",
        "unknown-field",
        "negative-timeout",
        "zero-timeout",
        "invalid-method",
        "http-with-path",
        "missing-path",
        "file-with-url",
        "file-with-method",
        "invalid-transport",
        "missing-transport",
    ),
)
def test_invalid_config(tmp_path, source, location, error):
    path = write_job(tmp_path / "job.yaml", source)

    with pytest.raises(ValidationError) as exc:
        load_config(path)

    errors = exc.value.errors()

    assert len(errors) == 1
    assert errors[0]["loc"] == location
    assert errors[0]["type"] == error


@pytest.mark.parametrize(
    "timeout",
    (float("inf"), float("-inf"), float("nan")),
    ids=("infinity", "negative-infinity", "nan"),
)
def test_nonfinite_timeout(tmp_path, timeout):
    path = write_job(
        tmp_path / "job.yaml",
        {
            "transport": "http",
            "url": URL,
            "timeout_s": timeout,
        },
    )

    with pytest.raises(ValidationError):
        load_config(path)


@pytest.mark.parametrize(
    "source",
    (
        {"transport": "http", "url": URL},
        {"transport": "file", "path": "delivery.zip"},
    ),
    ids=("http", "file"),
)
@pytest.mark.parametrize(
    "limit",
    (0, 1, 1024, 1024**2, 1024**3),
)
def test_byte_limit(tmp_path, source, limit):
    path = write_job(
        tmp_path / "job.yaml",
        {**source, "max_bytes": limit},
    )

    job = load_config(path)

    assert job.source.max_bytes == limit


@pytest.mark.parametrize(
    "source",
    (
        {"transport": "http", "url": URL},
        {"transport": "file", "path": "delivery.zip"},
    ),
    ids=("http", "file"),
)
@pytest.mark.parametrize(
    "limit",
    (-1, 1.5, True, False, "100", None),
    ids=("negative", "float", "true", "false", "string", "null"),
)
def test_invalid_byte_limit(tmp_path, source, limit):
    path = write_job(
        tmp_path / "job.yaml",
        {**source, "max_bytes": limit},
    )

    with pytest.raises(ValidationError):
        load_config(path)


def test_relative_paths(tmp_path):
    path = write_job(
        tmp_path / "job.yaml",
        {
            "transport": "file",
            "path": "inbox/lidar-tile.tif",
        },
    )

    job = load_config(path)

    assert isinstance(job.source, FileSource)
    assert job.archive_root == Path("sandbox/archive")
    assert job.source.path == Path("inbox/lidar-tile.tif")
    assert not job.archive_root.is_absolute()
    assert not job.source.path.is_absolute()


def test_independent_params(tmp_path):
    source = {"transport": "http", "url": URL}

    a = load_config(write_job(tmp_path / "a.yaml", source, "a"))
    b = load_config(write_job(tmp_path / "b.yaml", source, "b"))

    a.source.params["limit"] = 100

    assert b.source.params == {}


@pytest.mark.parametrize(
    ("name", "transport"),
    (
        ("quahog", HttpSource),
        ("cultural-exchange", FileSource),
    ),
)
def test_existing_jobs(name, transport):
    job = load_config(EXAMPLES / f"{name}.yaml")

    assert isinstance(job, MudlarkJob)
    assert isinstance(job.source, transport)
    assert job.case == name
    assert not job.archive_root.is_absolute()


@pytest.mark.parametrize(
    "name",
    (
        "",
        ".",
        "..",
        "../elsewhere",
        "/tmp",
        "a/b",
        "a\\b",
        "a\nb",
        "a\tb",
        "a\x00b",
        "a\x1bb",
        "a" * 129,
    ),
)
def test_archive_name(job: MudlarkJob, name: str):
    data = job.model_dump()

    for field in ("case", "source_name"):
        with pytest.raises(ValidationError):
            MudlarkJob.model_validate({**data, field: name})


@pytest.mark.parametrize(
    "name",
    (
        "babylon-build-it-so",
        "ea-flood-monitoring",
        "epochA",
        "epochB-1m",
        "orford_2026",
        "survey.01",
    ),
)
def test_valid_archive_name(job, name):
    data = job.model_dump()

    for field in ("case", "source_name"):
        current = MudlarkJob.model_validate({**data, field: name})

        assert getattr(current, field) == name


@pytest.mark.parametrize(
    "name",
    (
        "epochA/delivery.zip",
        "epochB-1m/delivery.zip",
        "orford/2026-11-01",
        "Snape tidal readings",
    ),
)
def test_descriptive_name(tmp_path, name):
    path = write_job(
        tmp_path / "job.yaml",
        {"transport": "file", "path": "delivery.zip"},
        name=name,
    )

    assert load_config(path).name == name


@pytest.mark.parametrize(
    "value",
    (
        "",
        "   ",
        "a\nb",
        "a\tb",
        "a\x00b",
        "a\x1bb",
    ),
)
def test_invalid_label(job, value):
    data = job.model_dump()

    for field in ("name", "licence"):
        with pytest.raises(ValidationError):
            MudlarkJob.model_validate({**data, field: value})


@pytest.mark.parametrize(
    "path",
    (
        "",
        ".",
        "..",
        "inbox/..",
        "inbox/bad\nname.zip",
        "inbox/bad\tname.zip",
        "inbox/bad\\name.zip",
        "inbox/bad\x00name.zip",
        "inbox/bad\x1bname.zip",
    ),
)
def test_invalid_local_name(tmp_path, path):
    config = write_job(
        tmp_path / "job.yaml",
        {"transport": "file", "path": path},
    )

    with pytest.raises(ValidationError):
        load_config(config)


@pytest.mark.parametrize(
    "url",
    (
        "https://user:pw@example.test/licence",
        "https://example.test/licence?key=secret",
        "https://example.test/licence#fragment",
        "file:///tmp/licence",
        "not a URL",
    ),
)
def test_invalid_licence_url(job, url):
    data = job.model_dump()

    with pytest.raises(ValidationError):
        MudlarkJob.model_validate({**data, "licence_url": url})


@pytest.mark.parametrize(
    "field",
    (
        "case",
        "name",
        "source_name",
        "licence",
        "archive_root",
        "source",
    ),
)
def test_missing_field(job, field):
    data = job.model_dump()
    del data[field]

    with pytest.raises(ValidationError) as exc:
        MudlarkJob.model_validate(data)

    errors = exc.value.errors()

    assert errors[0]["loc"] == (field,)
    assert errors[0]["type"] == "missing"

def test_optional_licence_url(job):
    data = job.model_dump()
    del data["licence_url"]

    assert MudlarkJob.model_validate(data).licence_url is None

    data["licence_url"] = None

    assert MudlarkJob.model_validate(data).licence_url is None

@pytest.mark.parametrize(
    "field",
    (
        "manifest",
        "archive_key",
        "digest",
        "byte_size",
        "retrieved_at",
        "held",
        "surprise",
    ),
)
def test_unexpected_field(job, field):
    data = job.model_dump()

    with pytest.raises(ValidationError) as exc:
        MudlarkJob.model_validate({**data, field: "unexpected"})

    errors = exc.value.errors()

    assert errors[0]["loc"] == (field,)
    assert errors[0]["type"] == "extra_forbidden"


def test_malformed_yaml(tmp_path):
    path = tmp_path / "job.yaml"
    path.write_text("source: [", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid YAML"):
        load_config(path)


def test_empty_yaml(tmp_path):
    path = tmp_path / "job.yaml"
    path.write_text("", encoding="utf-8")

    with pytest.raises(ValidationError):
        load_config(path)


def test_missing_config(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "missing.yaml")
