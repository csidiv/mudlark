import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import mudlark.main as m
from mudlark.main import (
    BadEntry,
    DigestMismatch,
    Missing,
    Orphan,
    SizeMismatch,
    Verified,
    record,
    store,
)


def filed(job, data=b"mudlark", when=None):
    c = store((data,), job)
    entry = m.enrich(
        job=job,
        source_ref=str(job.source.url),
        archive_key=c.path.relative_to(job.archive_root).as_posix(),
        digest=c.digest,
        byte_size=c.byte_size,
        held=c.held,
        retrieved_at=when or datetime.now(UTC),
    )
    record(entry, m.manifest_path(job))
    return c, entry


def findings(job):
    return list(m.verify_manifest(job))


def edit_line(job, **changes):
    manifest = m.manifest_path(job)
    row = json.loads(manifest.read_text(encoding="utf-8"))
    row.update(changes)
    manifest.write_text(json.dumps(row) + "\n", encoding="utf-8")


# Tests for state table
def test_empty_archive(job):
    assert findings(job) == []


def test_complete(job):
    c, _ = filed(job)
    assert findings(job) == [Verified(c.path, c.digest)]


def test_orphan(job):
    c = store((b"mudlark",), job)
    assert findings(job) == [Orphan(c.path)]


def test_missing(job):
    c, _ = filed(job)
    c.path.unlink()
    assert findings(job) == [Missing(c.path)]


@pytest.mark.parametrize(
    ("damage", "kind"),
    ((b"x", SizeMismatch), (b"mudlarK", DigestMismatch)),
)
def test_corrupt(job, damage, kind):
    c, _ = filed(job)
    c.path.write_bytes(damage)

    [finding] = findings(job)
    assert isinstance(finding, kind)


# Identity / portability tests.
def test_repeated_events(job):
    t = datetime(2026, 1, 1, tzinfo=UTC)
    first, _ = filed(job, when=t)
    filed(job, when=t + timedelta(hours=1))

    lines = m.manifest_path(job).read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]

    assert [r["held"] for r in rows] == [False, True]
    assert rows[0]["retrieved_at"] != rows[1]["retrieved_at"]
    assert rows[0]["archive_key"] == rows[1]["archive_key"]
    assert findings(job) == [Verified(first.path, first.digest)] * 2


def test_moved_root(job):
    c, entry = filed(job)

    moved = job.archive_root.with_name(job.archive_root.name + "-moved")
    job.archive_root.rename(moved)
    job = job.model_copy(update={"archive_root": moved})

    assert findings(job) == [Verified(moved / entry["archive_key"], c.digest)]


# Malformed ledger checks.
@pytest.mark.parametrize(
    "changes",
    (
        {"schema_version": 2},
        {"byte_size": -1},
        {"retrieved_at": "2026-01-01T12:00:00"},
        {"source_ref": "https://user:pw@example.test/"},
        {"case": "other"},
        {"surprise": 1},
        {"archive_key": "case/source/x.json"},
        {"archive_key": "../elsewhere.json"},
        {"archive_key": "/tmp/object.json"},
    ),
)
def test_bad_apple(job, changes):
    filed(job)
    edit_line(job, **changes)

    bad = [f for f in findings(job) if isinstance(f, BadEntry)]
    assert [b.line for b in bad] == [1]


def test_garbage_line(job):
    c, _ = filed(job)

    with m.manifest_path(job).open("ab") as f:
        f.write(b"not json\n")

    good, bad = findings(job)

    assert good == Verified(c.path, c.digest)
    assert isinstance(bad, BadEntry)
    assert bad.line == 2


def test_digest_traversal(job):
    filed(job)
    evil = "../" + "0" * 64
    edit_line(
        job,
        digest=evil,
        archive_key=f"{job.case}/{job.source_name}/{evil}.json",
    )

    kinds = {type(f) for f in findings(job)}
    assert kinds == {Missing, Orphan}


def test_truncated_last_line(job):
    filed(job)

    manifest = m.manifest_path(job)
    truncated = manifest.read_bytes().rstrip(b"\n")
    manifest.write_bytes(truncated)

    assert any(isinstance(f, BadEntry) and f.line == 1 for f in findings(job))

    with pytest.raises(OSError, match="unterminated"):
        record({}, manifest)

    assert manifest.read_bytes() == truncated


def test_redirected_case_dir(job, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    job.archive_root.mkdir(parents=True, exist_ok=True)

    (job.archive_root / job.case).symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(ValueError, match="redirected"):
        store((b"mudlark",), job)

    assert list(elsewhere.iterdir()) == []


def test_public_ref():
    url = "https://user:pw@example.test:8443/1/b?key=secret#frag"
    assert m.public_ref(url) == "https://example.test:8443/1/b"


def test_audit_exit_code(job, monkeypatch):
    monkeypatch.setattr(m, "load_config", lambda _: job)

    assert m.audit(Path("job.yaml")) == 1

    c, _ = filed(job)
    assert m.audit(Path("job.yaml")) == 0

    c.path.write_bytes(b"x")
    assert m.audit(Path("job.yaml")) == 1
