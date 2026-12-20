import hashlib
import json
import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

import mudlark.main as m
from mudlark.config import HttpSource, MudlarkJob
from mudlark.main import (
    DigestMismatch,
    Verified,
    check_object,
    record,
    store,
)

B = 1024 * 1024
SIZES = [
    0,
    1,
    B - 1,
    B,
    B + 1,
    3 * B + 21,
]


class ChunkedByteStream(httpx.SyncByteStream):
    def __init__(self, chunks: tuple[bytes, ...], fail_at: int | None = None):
        self._chunks = chunks
        self._fail_at = fail_at
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        for i, chunk in enumerate(self._chunks):
            if i == self._fail_at:
                raise httpx.ReadError("stream interrupted")

            yield chunk

    def close(self) -> None:
        self.closed = True


# Substitute network
def _patch_http(
    monkeypatch: pytest.MonkeyPatch,
    job: MudlarkJob,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    real_client = httpx.Client

    def client_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(m.httpx, "Client", client_factory)
    monkeypatch.setattr(m, "load_config", lambda _: job)

    # Incremental writes without large fixtures
    monkeypatch.setattr(m, "STREAM_CHUNK_BYTES", 3)


def _assert_unfiled(job: MudlarkJob) -> None:
    directory = job.archive_root / job.case / job.source_name
    manifest = job.archive_root / job.case / "manifest.jsonl"

    assert not manifest.exists()
    assert not directory.exists() or not list(directory.iterdir())


# Hash files across read buf boundaries, inc. empty files.
# Now test_"check_object".
@pytest.mark.parametrize("n", SIZES)
def test_hash_file(tmp_path, n: int):
    pattern = bytes(range(256))
    data = (pattern * ((n // len(pattern)) + 1))[:n]

    path = tmp_path / "object.bin"
    path.write_bytes(data)

    digest = hashlib.sha256(data).hexdigest()

    assert check_object(path, digest, n) == Verified(path, digest)


# Verification compares content with expected identity.
# Now test_"check_object".
def test_verify_digest(tmp_path: Path):
    data = b"mudlark"

    path = tmp_path / "object_bin"
    path.write_bytes(data)

    digest = hashlib.sha256(data).hexdigest()
    uh_oh = hashlib.sha256(b"uh_oh").hexdigest()

    assert check_object(path, digest) == Verified(path, digest)
    assert check_object(path, uh_oh) == DigestMismatch(path, uh_oh, digest)


# Identical content retains address, regardless of chunk boundaries
def test_same_payloads(job: MudlarkJob):
    data = b'{"items": []}'

    first = store((data,), job)

    ts = 1_700_042_069
    os.utime(first.path, (ts, ts))

    # Old mtime for rewrite.
    old_ts = first.path.stat().st_mtime_ns

    second = store(iter((data[:5], data[5:])), job)

    assert first.path == second.path
    assert first.digest == second.digest
    assert first.byte_size == second.byte_size

    assert not first.held
    assert second.held

    assert first.path.read_bytes() == data
    assert first.path.stat().st_mtime_ns == old_ts
    assert list(first.path.parent.iterdir()) == [first.path]


# Check later acquisition doesn't overwrite earlier one (diff bytes, diff addresses etc.).
def test_diff_payloads(job: MudlarkJob):
    a = b'{"level": 1}'
    b = b'{"level": 2}'

    first = store((a,), job).path
    second = store((b,), job).path

    assert first != second
    assert first.read_bytes() == a
    assert second.read_bytes() == b

    assert first.stem == hashlib.sha256(a).hexdigest()
    assert second.stem == hashlib.sha256(b).hexdigest()


# Catch size/digest mismatches without tampering with evidence
@pytest.mark.parametrize(
    ("corrupt", "err"),
    (
        (b"x", "archive size mismatch"),
        (b"xyz", "digest mismatch"),
    ),
)
def test_corrupt_dupe(job, corrupt, err):
    path = store((b"abc",), job).path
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

    c = store(iter(chunks), job)

    assert c.path.read_bytes() == data
    assert c.digest == hashlib.sha256(data).hexdigest()
    assert c.byte_size == len(data)
    assert c.path.stem == c.digest
    assert list(c.path.parent.iterdir()) == [c.path]


def test_record(tmp_path):
    manifest = tmp_path / "manifest.jsonl"

    first = {"retrieved_at": "2026-12-17T12:00:00+00:00"}
    second = {"retrieved_at": "2026-12-17T13:00:00+00:00"}

    record(first, manifest)
    record(second, manifest)

    rows = [
        json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()
    ]

    assert rows == [first, second]


def test_interrupted_input(job: MudlarkJob):
    def chunks() -> Iterator[bytes]:
        yield b"mud"
        raise OSError("source interrupted")

    with pytest.raises(OSError, match="source interrupted"):
        store(chunks(), job)

    _assert_unfiled(job)


# lstat reg test
def test_symlink_dupe(job: MudlarkJob):
    data = b"mudlark"
    path = store((data,), job).path

    target = path.with_name("target.bin")
    path.rename(target)
    path.symlink_to(target)

    with pytest.raises(RuntimeError, match="not a regular file"):
        store((data,), job)

    assert path.is_symlink()
    assert target.read_bytes() == data


# Check both sides of byte limit.
def test_max_bytes(job: MudlarkJob):
    chunks = (b"abc", b"def")

    with pytest.raises(ValueError, match="input exceeds"):
        store(chunks, job, max_bytes=5)

    _assert_unfiled(job)

    c = store(chunks, job, max_bytes=6)

    assert c.byte_size == 6
    assert list(c.path.parent.iterdir()) == [c.path]
    assert c.path.read_bytes() == b"abcdef"


# Offline acquition path test; stubbed inputs.
def test_main(job: MudlarkJob, monkeypatch, capsys):
    src = job.source
    assert isinstance(src, HttpSource)

    data = b'{"level": 42}'
    digest = hashlib.sha256(data).hexdigest()
    source_ref = str(src.url)

    stream = ChunkedByteStream((data[:5], data[5:]))

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers.get("Accept-Encoding") == "identity"
        assert req.method == src.method

        return httpx.Response(
            200,
            headers={"Content-Length": str(len(data))},
            stream=stream,
        )

    _patch_http(monkeypatch, job, handler)

    before = datetime.now(UTC)
    m.main(Path("job.yaml"))
    after = datetime.now(UTC)

    manifest = job.archive_root / job.case / "manifest.jsonl"
    lines = manifest.read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[-1])

    path = job.archive_root / row["archive_key"]
    retrieved_at = datetime.fromisoformat(row["retrieved_at"])

    assert path.read_bytes() == data
    assert row["digest"] == digest
    assert row["byte_size"] == len(data)
    assert row["source_ref"] == source_ref
    assert path.stem == digest
    assert before <= retrieved_at <= after

    assert list(path.parent.iterdir()) == [path]
    assert stream.closed

    assert row["schema_version"] == 1
    assert row["method"] == src.method
    assert row["archive_key"] == (f"{job.case}/{job.source_name}/{digest}.json")

    # Reg test for removed debug statements (expand to URL redaction
    # and auth request testing during when writing def resolve_auth).
    captured = capsys.readouterr()

    assert captured.out == ""
    assert data.decode() not in captured.err
    assert source_ref not in captured.err


# Rejected/incomplete responses should not enter custody
@pytest.mark.parametrize(
    ("status", "headers", "fail_at", "error", "err"),
    (
        (404, {}, None, RuntimeError, "HTTP request failed: 404"),
        (206, {}, None, RuntimeError, "HTTP request failed: 206"),
        (
            200,
            {"Content-Length": "100"},
            None,
            ValueError,
            "size mismatch",
        ),
        (
            200,
            {"Content-Encoding": "gzip"},
            None,
            RuntimeError,
            "unexpected content encoding",
        ),
        (200, {}, 1, httpx.ReadError, "stream interrupted"),
    ),
)
def test_http_failures(
    job: MudlarkJob,
    monkeypatch,
    capsys,
    status,
    headers,
    fail_at,
    error,
    err,
):
    stream = ChunkedByteStream((b"mud", b"lark"), fail_at)

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            headers=headers,
            stream=stream,
        )

    _patch_http(monkeypatch, job, handler)

    with pytest.raises(error, match=err):
        m.main(Path("job.yaml"))

    _assert_unfiled(job)

    assert stream.closed
    assert "LEDGER" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "headers",
    (
        {},
        {"Content-Length": "6"},
    ),
)
def test_http_download_limit(job: MudlarkJob, monkeypatch, headers):
    src = job.source
    assert isinstance(src, HttpSource)

    src = src.model_copy(update={"max_bytes": 4})
    job = job.model_copy(update={"source": src})

    stream = ChunkedByteStream((b"ab", b"cd", b"ef"))

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=headers, stream=stream)

    _patch_http(monkeypatch, job, handler)

    with pytest.raises(ValueError, match="input exceeds 4 bytes"):
        m.main(Path("job.yaml"))

    _assert_unfiled(job)

    assert stream.closed


def test_publish_failure(job: MudlarkJob, monkeypatch, capsys):
    def boom(*_args, **_kwargs):
        raise PermissionError("link denied")

    monkeypatch.setattr(m.os, "link", boom)

    with pytest.raises(PermissionError, match="link denied"):
        store((b"mudlark",), job)

    _assert_unfiled(job)
    assert "LEDGER" not in capsys.readouterr().err


def test_record_failure(job: MudlarkJob, capsys):
    data = b"mudlark"
    c = store((data,), job)

    src = job.source
    assert isinstance(src, HttpSource)

    manifest = job.archive_root / job.case / "manifest.jsonl"
    manifest.mkdir()

    entry = m.enrich(
        job=job,
        source_ref=str(src.url),
        archive_key=c.path.relative_to(job.archive_root).as_posix(),
        digest=c.digest,
        byte_size=c.byte_size,
        held=c.held,
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    with pytest.raises(OSError, match="manifest is not a regular file"):
        record(entry, manifest)

    assert c.path.read_bytes() == data
    assert "LEDGER" not in capsys.readouterr().err
