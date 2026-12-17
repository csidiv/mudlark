import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

import mudlark.main as m
from mudlark.config import MudlarkJob
from mudlark.main import (
    HASH_CHUNK_BYTES,
    DigestMismatch,
    Verified,
    enrich,
    hash_file,
    record,
    store,
    verify_digest,
)

B = HASH_CHUNK_BYTES
SIZES = [
    0,
    1,
    B - 1,
    B,
    B + 1,
    3 * B + 21,
]


# Check bytes, address, digest and fetch.
def test_manifest_digest(job: MudlarkJob):
    data = b'{"items": []}'
    source_ref = str(job.source.url)
    retrieved_at = datetime(2026, 1, 1, tzinfo=UTC)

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

    ts = 1_700_042_069
    os.utime(first, (ts, ts))

    # Old mtime for rewrite.
    old_ts = first.stat().st_mtime_ns

    second, _, _ = store(data, job)

    assert first == second
    assert first.read_bytes() == data

    new_ts = second.stat().st_mtime_ns

    assert new_ts == old_ts, f"File's mtime has changed from {old_ts} to {new_ts}"


# Check later acquisition doesn't overwrite earlier one (diff bytes, diff addresses etc.).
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


# Offline acquition path test; stubbed inputs.
def test_main(job: MudlarkJob, monkeypatch, capsys):
    data = b'{"level": 42}'
    source_ref = str(job.source.url)

    monkeypatch.setattr(m, "load_config", lambda _: job)
    monkeypatch.setattr(m, "fetch", lambda *args, **kwargs: (source_ref, data))

    m.main(Path("job.yaml"))

    manifest = job.archive_root / job.case / "manifest.jsonl"
    row = json.loads(manifest.read_text(encoding="utf-8"))

    path = Path(row["local_path"])

    assert path.read_bytes() == data
    assert row["digest"] == hashlib.sha256(data).hexdigest()
    assert row["byte_size"] == len(data)
    assert row["source_ref"] == source_ref
    assert path.stem == row["digest"]

    # Regression test for removed debug statements (expand to URL redaction
    # and auth request testing during when writing def resolve_auth).
    captured = capsys.readouterr()
    output = captured.out + captured.err

    assert repr(data) not in output
    assert source_ref not in output


# Test for empty input keys, variable chunk sizes and multiple reads.
@pytest.mark.parametrize("n", SIZES)
def test_hash_file(tmp_path, n: int):
    pattern = bytes(range(256))
    data = (pattern * ((n // len(pattern)) + 1))[:n]

    path = tmp_path / "object.bin"
    path.write_bytes(data)

    assert hash_file(path) == hashlib.sha256(data).hexdigest()


# Verification *should* be able to distinguish between intact data
# and a mistmatch.
def test_verify_digest(tmp_path: Path):
    data = b"mudlark"

    path = tmp_path / "object_bin"
    path.write_bytes(data)

    digest = hashlib.sha256(data).hexdigest()
    uh_oh = hashlib.sha256(b"uh_oh").hexdigest()

    assert verify_digest(path, digest) == Verified(path, digest)
    assert verify_digest(path, uh_oh) == DigestMismatch(path, uh_oh, digest)


# Catch size/digest mismatches without tampering with evidence
@pytest.mark.parametrize(
    ("corrupt", "err"),
    (
        (b"x", "archive size mismatch"),
        (b"xyz", "digest mismatch"),
    ),
)
def test_corrupt_dupe(job, corrupt, err):
    path, _, _ = store(b"abc", job)
    path.write_bytes(corrupt)

    with pytest.raises(RuntimeError, match=err):
        store(b"abc", job)

    assert path.read_bytes() == corrupt


def test_record(tmp_path):
    path = tmp_path / "object.json"
    manifest = tmp_path / "manifest.jsonl"

    first = {"retrieved_at": "2026-12-17T12:00:00+00:00"}
    second = {"retrieved_at": "2026-12-17T13:00:00+00:00"}

    record(first, path, manifest)
    record(second, path, manifest)

    rows = [
        json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()
    ]

    assert rows == [
        {**first, "local_path": str(path)},
        {**second, "local_path": str(path)},
    ]

    assert "local_path" not in first
    assert "local_path" not in second
