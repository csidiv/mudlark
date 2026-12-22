import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import yaml

import mudlark.main as m
import mudlark.cli as cli
from mudlark.config import FileSource, load_config


def local_job(job, path, limit=16 * 1024 * 1024):
    source = FileSource(
        transport="file",
        path=path,
        max_bytes=limit,
    )

    return job.model_copy(update={"source": source})


def write_job(path, job):
    data = job.model_dump(mode="json")
    path.write_text(yaml.safe_dump(data))
    return path


def zip_bytes():
    output = io.BytesIO()

    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("terrain/a.tif", b"\x00\x01\x02\xff")
        archive.writestr("licence.txt", b"demo")

    return output.getvalue()


def mock_http(monkeypatch, handler):
    client = httpx.Client

    def make_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return client(*args, **kwargs)

    monkeypatch.setattr(m.httpx, "Client", make_client)


def no_publication(job):
    case = job.archive_root / job.case

    assert not (case / "manifest.jsonl").exists()
    assert not list(case.glob("*/*.blob"))
    assert not list(case.glob("*/.stage-*"))


@pytest.mark.parametrize(
    "size",
    (
        0,
        m.STREAM_CHUNK_BYTES - 1,
        m.STREAM_CHUNK_BYTES,
        m.STREAM_CHUNK_BYTES + 1,
        3 * m.STREAM_CHUNK_BYTES + 21,
        None,
    ),
)
def test_transport_identity(job, tmp_path, monkeypatch, size):
    if size is None:
        data = zip_bytes()
    else:
        data = (bytes(range(256)) * (size // 256 + 1))[:size]

    path = tmp_path / "original.zip"
    path.write_bytes(data)

    local = local_job(job, path)

    file_config = write_job(tmp_path / "file.yaml", local)
    http_config = write_job(tmp_path / "http.yaml", job)

    def handler(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, content=data)

    mock_http(monkeypatch, handler)

    before = datetime.now(UTC)

    first = m.run(load_config(file_config))
    second = m.run(load_config(http_config))

    after = datetime.now(UTC)

    digest = hashlib.sha256(data).hexdigest()

    assert first["held"] is False
    assert second["held"] is True

    assert first["source_ref"] == path.name
    assert second["source_ref"] == str(job.source.url)

    for row in (first, second):
        assert row["digest"] == digest
        assert row["byte_size"] == len(data)
        assert row["licence"] == job.licence
        assert before <= datetime.fromisoformat(row["retrieved_at"]) <= after
        assert row["archive_key"] == f"{job.case}/{job.source_name}/{digest}.blob"

    assert (job.archive_root / first["archive_key"]).read_bytes() == data

    result = m.audit(job.archive_root, job.case)

    assert result["ok"]
    assert result["events"] == 2
    assert result["objects"] == 1


def test_file_never_constructs_http_client(job, tmp_path, monkeypatch):
    path = tmp_path / "original"
    path.write_bytes(b"mudlark")

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected HTTP client")

    monkeypatch.setattr(m.httpx, "Client", forbidden)

    assert m.run(local_job(job, path))["byte_size"] == 7


def test_http_parameters(job, monkeypatch):
    src = job.source.model_copy(
        update={
            "method": "POST",
            "params": {"window": "private"},
            "timeout_s": 7.0,
            "follow_redirects": True,
        }
    )

    seen = []

    def handler(request):
        seen.append(request)

        if len(seen) == 1:
            assert request.method == "POST"
            assert request.url.params["window"] == "private"
            assert request.extensions["timeout"]["read"] == 7.0

            return httpx.Response(
                307,
                headers={"Location": "https://example.org/final?token=private"},
            )

        return httpx.Response(200, content=b"readings")

    mock_http(monkeypatch, handler)

    entry = m.run(job.model_copy(update={"source": src}))

    assert len(seen) == 2
    assert entry["source_ref"] == "https://example.org/final"
    assert "private" not in json.dumps(entry)


def test_two_windows_one_public_url(job, monkeypatch):
    def handler(request):
        return httpx.Response(
            200,
            content=request.url.params["date"].encode(),
        )

    mock_http(monkeypatch, handler)

    rows = []

    for day in ("2026-01-01", "2026-01-02"):
        source = job.source.model_copy(update={"params": {"date": day}})
        current = job.model_copy(update={"source": source, "name": f"orford/{day}"})
        rows.append(m.run(current))

    assert rows[0]["source_ref"] == rows[1]["source_ref"]
    assert rows[0]["name"] != rows[1]["name"]
    assert rows[0]["digest"] != rows[1]["digest"]


def test_timeout(job, monkeypatch):
    def handler(request):
        raise httpx.ReadTimeout("timeout", request=request)

    mock_http(monkeypatch, handler)

    with pytest.raises(httpx.ReadTimeout):
        m.run(job)

    no_publication(job)


@pytest.mark.parametrize("length", ("bad", "-1", "+9"))
def test_invalid_length(job, monkeypatch, length):
    def handler(request):
        return httpx.Response(
            200,
            headers={"Content-Length": length},
            content=b"mud",
        )

    mock_http(monkeypatch, handler)

    with pytest.raises(ValueError):
        m.run(job)

    no_publication(job)


def test_empty_budget(job, tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"")

    assert m.run(local_job(job, path, 0))["byte_size"] == 0

    path.write_bytes(b"x")

    with pytest.raises(ValueError, match="input exceeds"):
        m.run(local_job(job, path, 0))


def test_invalid_job_has_no_side_effects(job, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected HTTP client")

    monkeypatch.setattr(m.httpx, "Client", forbidden)

    path = tmp_path / "bad.yaml"
    data = job.model_dump(mode="json")
    data["source"]["timout_s"] = 5
    path.write_text(yaml.safe_dump(data))

    assert cli.main(["collect", "--config", str(path)]) == 1
    assert not job.archive_root.exists()

@pytest.mark.parametrize("kind", ("absent", "directory", "fifo", "symlink"))
def test_unsupported_input(job, tmp_path, kind):
    path = tmp_path / "input"

    if kind == "directory":
        path.mkdir()

    if kind == "fifo":
        os.mkfifo(path)

    if kind == "symlink":
        target = tmp_path / "target"
        target.write_bytes(b"data")
        path.symlink_to(target)

    with pytest.raises((ValueError, OSError)):
        m.run(local_job(job, path))

    no_publication(job)


def test_duplicate_keeps_inode(job, tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"mudlark")

    current = local_job(job, path)
    first = m.run(current)

    blob = job.archive_root / first["archive_key"]
    inode = blob.stat().st_ino

    second = m.run(current)

    assert second["held"]
    assert blob.stat().st_ino == inode


def test_redirected_directory(job, tmp_path):
    directory = job.archive_root / job.case
    directory.mkdir(parents=True)

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    (directory / job.source_name).symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(ValueError, match="redirected"):
        m.store((b"mud",), job)

    assert not list(elsewhere.iterdir())


def test_moved_archive_offline(job, tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"mudlark")

    m.run(local_job(job, path))
    path.unlink()

    moved = tmp_path / "moved"
    job.archive_root.rename(moved)

    assert m.audit(moved, job.case)["ok"]


def test_subprocess_collect(job, tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"mudlark")

    config = write_job(tmp_path / "local.yaml", local_job(job, path))

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mudlark.cli",
            "collect",
            "--config",
            str(config),
            "--json",
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert result.stderr == ""
    assert json.loads(result.stdout)["byte_size"] == 7
