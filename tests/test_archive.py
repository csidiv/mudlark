import hashlib
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

import mudlark.main as m
from mudlark.config import MudlarkJob
from mudlark.main import enrich, record, store


@pytest.fixture
def job(tmp_path: Path) -> MudlarkJob:
    return MudlarkJob.model_validate(
        {
            "case": "babylon",
            "name": "orford",
            "source_name": "environment-agency",
            "licence": "OGL-UK-3.0",
            "licence_url": (
                "https://www.nationalarchives.gov.uk/"
                "doc/open-government-licence/version/3/"
            ),
            "source": {
                "transport": "http",
                "url": "https://example.test/readings",
            },
            "archive_root": tmp_path / "archive",
        }
    )


def test_manifest_digest(job: MudlarkJob):
    data = b'{"items": []}'
    source_ref = str(job.source.url)
    retrieved_at = datetime.now(UTC)

    path, digest, byte_size = store(data, job)

    entry = enrich(
        job=job,
        source_ref=source_ref,
        digest=digest,
        byte_size=byte_size,
        retrieved_at=retrieved_at,
    )

    manifest = job.archive_root / job.case / "manifest.jsonl"

    record(entry, path, manifest)

    stored = path.read_bytes()
    row = json.loads(manifest.read_text(encoding="utf-8").splitlines()[-1])

    assert stored == data
    assert row["digest"] == hashlib.sha256(stored).hexdigest()
    assert Path(row["local_path"]) == path
    assert row["byte_size"] == len(stored)
    assert row["retrieved_at"] == retrieved_at.isoformat()
    assert path.stem == row["digest"]


def test_same_payloads(job: MudlarkJob):
    data = b'{"items": []}'

    first, _, _ = store(data, job)
    first_ts = time.time() - 42069
    os.utime(first, (first_ts, first_ts))

    old_ts = first.stat().st_mtime_ns

    second, _, _ = store(data, job)

    assert first == second, f"first: {first}\nsecond: {second}\n"

    assert first.read_bytes() == data

    items = list(first.parent.iterdir())

    assert len(items) == 1, f"Found {len(items)}:\n{items}"

    new_ts = second.stat().st_mtime_ns
    assert new_ts == old_ts, f"File's mtime has changed from {old_ts} to {new_ts}"


def test_diff_payloads(job: MudlarkJob):
    a = b'{"level": 1}'
    b = b'{"level": 2}'

    first, _, _ = store(a, job)
    second, _, _ = store(b, job)

    assert first != second
    assert first.read_bytes() == a
    assert second.read_bytes() == b

    assert first.stem == hashlib.sha256(a).hexdigest()
    assert second.stem == hashlib.sha256(b).hexdigest()


def test_main(job: MudlarkJob, monkeypatch):
    data = b'{"level": 42}'
    source_ref = str(job.source.url)

    monkeypatch.setattr(m, "load_config", lambda _: job)
    monkeypatch.setattr(m, "fetch", lambda *args, **kwargs: (source_ref, data))

    m.main(Path("blah.yaml"))

    manifest = job.archive_root / job.case / "manifest.jsonl"
    row = json.loads(manifest.read_text(encoding="utf-8"))

    path = Path(row["local_path"])

    assert path.read_bytes() == data
    assert row["digest"] == hashlib.sha256(data).hexdigest()
    assert row["byte_size"] == len(data)
    assert row["source_ref"] == source_ref
    assert path.stem == row["digest"]
