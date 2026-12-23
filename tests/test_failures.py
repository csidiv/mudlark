from contextlib import contextmanager

import pytest

import mudlark.main as m
from mudlark.config import FileSource


def local(job, tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"mudlark")

    return job.model_copy(
        update={
            "source": FileSource(transport="file", path=path),
        }
    )


def fail(*args, **kwargs):
    raise OSError("injected failure")


def test_file_sync_failure(job, monkeypatch):
    monkeypatch.setattr(m.os, "fsync", fail)

    with pytest.raises(OSError, match="injected failure"):
        m.store((b"mud",), job)

    case = job.archive_root / job.case

    assert not list(case.glob("*/*.blob"))
    assert not list(case.glob("*/.stage-*"))


def test_directory_sync_after_link(job, tmp_path, monkeypatch):
    current = local(job, tmp_path)

    monkeypatch.setattr(m, "fsync_dir", fail)

    with pytest.raises(m.RetainedError) as caught:
        m.run(current)

    assert (job.archive_root / caught.value.key).read_bytes() == b"mudlark"
    assert isinstance(caught.value.__cause__, OSError)
    assert not (job.archive_root / job.case / "manifest.jsonl").exists()


def test_sync_after_append(job, tmp_path, monkeypatch):
    current = local(job, tmp_path)
    original = m.fsync_dir

    def sync(directory):
        if directory == job.archive_root / job.case:
            raise OSError("ledger sync failed")

        original(directory)

    monkeypatch.setattr(m, "fsync_dir", sync)

    with pytest.raises(m.AppendUncertain) as caught:
        m.run(current)

    assert isinstance(caught.value.__cause__, OSError)

    manifest = job.archive_root / job.case / "manifest.jsonl"

    assert len(manifest.read_bytes().splitlines()) == 1
    assert m.audit(job.archive_root, job.case)["ok"]


def test_source_close_failure(job, monkeypatch):
    @contextmanager
    def source(src):
        yield "https://example.org/input", iter((b"mud",)), 3
        raise OSError("close failed")

    monkeypatch.setattr(m, "open_source", source)

    with pytest.raises(m.RetainedError) as caught:
        m.run(job)

    assert (job.archive_root / caught.value.key).read_bytes() == b"mud"


def test_read_failure(job):
    def chunks():
        yield b"mud"
        raise OSError("read failed")

    with pytest.raises(OSError, match="read failed"):
        m.store(chunks(), job)

    case = job.archive_root / job.case

    assert not list(case.glob("*/*.blob"))
    assert not list(case.glob("*/.stage-*"))


@pytest.mark.parametrize("expected", (2, 4))
def test_size_change(job, expected):
    with pytest.raises(ValueError, match="size mismatch"):
        m.store((b"mud",), job, expected_size=expected)

    assert not list(job.archive_root.rglob("*.blob"))


@pytest.mark.parametrize("failure", ("write", "close"))
def test_stage_failure(job, monkeypatch, failure):
    original = m.tempfile.NamedTemporaryFile

    class Stage:
        def __init__(self, *args, **kwargs):
            self.file = original(*args, **kwargs)
            self.name = self.file.name

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.file.close()

            if failure == "close":
                raise OSError("stage close failed")

        def write(self, chunk):
            if failure == "write":
                raise OSError("stage write failed")

            return self.file.write(chunk)

        def flush(self):
            self.file.flush()

        def fileno(self):
            return self.file.fileno()

    monkeypatch.setattr(m.tempfile, "NamedTemporaryFile", Stage)

    with pytest.raises(OSError):
        m.store((b"mud",), job)

    assert not list(job.archive_root.rglob("*.blob"))
    assert not list(job.archive_root.rglob(".stage-*"))
