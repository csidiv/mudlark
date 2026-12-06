import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from rich import print

from mudlark.config import HttpSource, MudlarkJob, load_config

BASE_HEADERS = {"User-Agent": "GroundBureau-Mudlark/0.1 (research; @groundbureau.net)"}


def fetch(url: str, headers: dict[str, str]) -> bytes:
    command = ["curl", "-4", "-sS"]

    for key, value in headers.items():
        command.extend(["-H", f"{key}: {value}"])

    print("REQUEST:", repr(url))
    command.append(url)
    print("COMMAND", command)

    result = subprocess.run(
        command,
        check=True,
        capture_output=True,
    )

    return result.stdout


def enrich(content: bytes, job: MudlarkJob, source_ref: str) -> dict:
    return {
        "case": job.case,
        "name": job.name,
        "source_name": job.source_name,
        "source_ref": source_ref,
        "retrieved_at": datetime.now(UTC).isoformat(),
        "byte_size": len(content),
        "checksum": hashlib.sha256(content).hexdigest(),
        "licence": job.licence,
        "licence_url": str(job.licence_url),
        "transport": job.source.transport,
    }


def filing_code(job: MudlarkJob) -> str:
    return f"gb--{job.case}//{job.name}"


def store(content: bytes, job: MudlarkJob) -> Path:
    checksum = hashlib.sha256(content).hexdigest()

    archive_file = job.archive_root / job.case / job.source_name / f"{checksum}.json"

    ts = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")

    if archive_file.exists():
        print("┌─ ALREADY IN CUSTODY ────────────────────────")
        print(f"│ {filing_code(job)}")
        print(f"│ {ts}")
        print("|")
        print(f"│ source   {job.source_name}")
        print(f"│ sha256   {checksum[:16]}")
        print("│ [bold]⊬ held[/bold]   identical prior record on file")
        print("└─────────────────────────────────────────────")

    else:
        archive_file.parent.mkdir(parents=True, exist_ok=True)
        archive_file.write_bytes(content)

        print("┌─ ACQUISITION ────────────────────")
        print(f"│ {filing_code(job)}")
        print(f"│ {ts}")
        print("|")
        print(f"│ source   {job.source_name}")
        print(f"│ sha256   {checksum[:16]}")
        print(f"│ [bold]⊢ filed[/bold]  {archive_file}")
        print("└──────────────────────────────────")

    return archive_file


def record(entry: dict, stored_path: Path, manifest_path: Path) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    record_entry = entry.copy()

    record_entry["local_path"] = str(stored_path)

    entry_json_str = json.dumps(record_entry)

    with manifest_path.open("a", encoding="utf-8") as f:
        f.write(entry_json_str + "\n")

    print("┌─ MANIFEST ───────────────────────")
    print(f"│ recorded {stored_path.name}")
    print(f"│ ledger   {manifest_path}")
    print("└──────────────────────────────────")


def main(config_path: Path) -> None:
    job = load_config(config_path)

    if isinstance(job.source, HttpSource):
        url = str(job.source.url)
        params = job.source.params

        query_parts = []

        for key, value in params.items():
            if value == "":
                query_parts.append(key)
            else:
                query_parts.append(f"{key}={value}")

        if query_parts:
            url = f"{url}?{'&'.join(query_parts)}"

        data = fetch(url, BASE_HEADERS)
        source_ref = url

    else:
        raise NotImplementedError(f"Unsupported transport: {job.source.transport}")

    entry = enrich(data, job, source_ref)
    stored_path = store(data, job)

    manifest_path = job.archive_root / job.case / "manifest.jsonl"

    record(entry, stored_path, manifest_path)

    print("stored exists?", stored_path.exists())
    print("manifest exists?", manifest_path.exists())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m mudlark.main <config-path>")

    main(Path(sys.argv[1]))
