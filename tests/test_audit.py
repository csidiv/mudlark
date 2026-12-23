import json

import pytest

import mudlark.main as m
from mudlark.config import FileSource


def collected(job, tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"mudlark")

    src = FileSource(transport="file", path=path)

    entry = m.run(job.model_copy(update={"source": src}))
    manifest = m.manifest_path(job.archive_root, job.case)
    blob = job.archive_root / entry["archive_key"]

    return entry, manifest, blob


@pytest.mark.parametrize(
    "damage",
    (
        "missing-ledger",
        "empty",
        "malformed",
        "unterminated",
        "wrong-case",
        "wrong-key",
        "missing-blob",
        "corrupt",
        "orphan",
        "stage",
    ),
)
def test_damage(job, tmp_path, damage):
    entry, manifest, blob = collected(job, tmp_path)

    match damage:
        case "missing-ledger":
            manifest.unlink()

        case "empty":
            manifest.write_bytes(b"")

        case "malformed":
            manifest.write_bytes(b"{\n")

        case "unterminated":
            manifest.write_bytes(manifest.read_bytes().rstrip(b"\n"))

        case "wrong-case":
            entry["case"] = "another"
            manifest.write_text(json.dumps(entry) + "\n")

        case "wrong-key":
            entry["archive_key"] = "../wrong.blob"
            manifest.write_text(json.dumps(entry) + "\n")

        case "missing-blob":
            blob.unlink()

        case "corrupt":
            blob.write_bytes(b"changed")

        case "orphan":
            (blob.parent / ("b" * 64 + ".blob")).write_bytes(b"extra")

        case "stage":
            (blob.parent / ".stage-abandoned").write_bytes(b"unfinished")

    result = m.audit(job.archive_root, job.case)

    assert not result["ok"]
    assert result["findings"]


def test_missing_ledger_still_finds_orphan(job, tmp_path):
    _, manifest, _ = collected(job, tmp_path)
    manifest.unlink()

    result = m.audit(job.archive_root, job.case)
    kinds = {item["kind"] for item in result["findings"]}

    assert "missing-ledger" in kinds
    assert "Orphan" in kinds


def test_verify_creates_nothing(job):
    result = m.audit(job.archive_root, job.case)

    assert not result["ok"]
    assert not job.archive_root.exists()


def test_unterminated_history_is_preserved(job, tmp_path):
    entry, manifest, _ = collected(job, tmp_path)

    damaged = manifest.read_bytes().rstrip(b"\n")
    manifest.write_bytes(damaged)

    with pytest.raises(OSError, match="unterminated"):
        m.record(entry, manifest)

    assert manifest.read_bytes() == damaged
