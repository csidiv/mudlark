import json
from datetime import UTC, datetime

import pytest

import mudlark.main as m
from mudlark.main import (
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


# Rewrite the only ledger line with some fields changed.
def edit_line(job, **changes):
    manifest = m.manifest_path(job)
    row = json.loads(manifest.read_text(encoding="utf-8"))
    row.update(changes)
    manifest.write_text(json.dumps(row) + "\n", encoding="utf-8")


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
