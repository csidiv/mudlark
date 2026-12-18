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

    path, digest, byte_size = store((data,), job)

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


# Identical content retains address, regardless of chunk boundaries
def test_same_payloads(job: MudlarkJob):
    data = b'{"items": []}'

    first, digest, byte_size = store((data,), job)

    ts = 1_700_042_069
    os.utime(first, (ts, ts))

    # Old mtime for rewrite.
    old_ts = first.stat().st_mtime_ns

    second = store(iter((data[:5], data[5:])), job)

    assert second == (first, digest, byte_size)
    assert first.read_bytes() == data
    assert first.stat().st_mtime_ns == old_ts
    assert list(first.parent.iterdir()) == [first]


# Check later acquisition doesn't overwrite earlier one (diff bytes, diff addresses etc.).
def test_diff_payloads(job: MudlarkJob):
    a = b'{"level": 1}'
    b = b'{"level": 2}'

    first, _, _ = store((a,), job)
    second, _, _ = store((b,), job)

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

    # Reg test for removed debug statements (expand to URL redaction
    # and auth request testing during when writing def resolve_auth).
    captured = capsys.readouterr()

    assert captured.out == ""
    assert data.decode() not in captured.err
    assert source_ref not in captured.err


# Hash files across read buf boundaries, inc. empty files.
@pytest.mark.parametrize("n", SIZES)
def test_hash_file(tmp_path, n: int):
    pattern = bytes(range(256))
    data = (pattern * ((n // len(pattern)) + 1))[:n]

    path = tmp_path / "object.bin"
    path.write_bytes(data)

    assert hash_file(path) == hashlib.sha256(data).hexdigest()


# Verification compares content with expected identity.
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
    path, _, _ = store((b"abc",), job)
    path.write_bytes(corrupt)

    with pytest.raises(RuntimeError, match=err):
        store((b"abc",), job)

    assert path.read_bytes() == corrupt
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize(
    "chunks",
    (
        (),  # Empty input handling
        (b"mudlark",),  # Single-chunk
        (b"mud", b"lark"),  # Incremental consumption
        (b"mud", b"", b"lark"),  # Empty chunks *shouldn't* terminate consumption
    ),
)
def test_store_chunks(job: MudlarkJob, chunks: tuple[bytes, ...]):
    data = b"".join(chunks)

    path, digest, byte_size = store(iter(chunks), job)

    assert path.read_bytes() == data
    assert digest == hashlib.sha256(data).hexdigest()
    assert byte_size == len(data)
    assert path.stem == digest
    assert list(path.parent.iterdir()) == [path]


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


def test_interrupted_input(job: MudlarkJob):
    def chunks():
        yield b"mud"
        raise OSError("source interrupted")

    with pytest.raises(OSError, match="source interrupted"):
        store(chunks(), job)

    directory = job.archive_root / job.case / job.source_name

    assert not list(directory.iterdir())


# lstat reg test
def test_symlink_dupe(job: MudlarkJob):
    data = b"mudlark"
    path, _, _ = store((data,), job)

    target = path.with_name("target.bin")
    path.rename(target)
    path.symlink_to(target)

    with pytest.raises(RuntimeError, match="not a regular file"):
        store((data,), job)

    assert path.is_symlink()
    assert target.read_bytes() == data


def test_max_bytes(job: MudlarkJob):
    chunks = (b"abc", b"def")
    directory = job.archive_root / job.case / job.source_name

    with pytest.raises(ValueError, match="input exceeds"):
        store(chunks, job, max_bytes=5)

    assert not list(directory.iterdir())

    path, _, byte_size = store(chunks, job, max_bytes=6)

    assert byte_size == 6
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == b"abcdef"
