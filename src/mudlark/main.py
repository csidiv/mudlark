import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
from rich import print
from rich.console import Console

from mudlark.config import HttpSource, MudlarkJob, load_config

console = Console()

BASE_HEADERS = {"User-Agent": "GroundBureau-Mudlark/0.1 (research; @groundbureau.net)"}


def fetch(client: httpx.Client, src: HttpSource) -> tuple[str, bytes]:
    request = client.build_request(
        src.method,
        str(src.url),
        params=src.params or None,
        timeout=src.timeout_s,
    )

    print("REQUEST:", request.method, request.url)

    with console.status("Scouring the web", spinner="bouncingBall"):
        response = client.send(request, follow_redirects=src.follow_redirects)

    print("RESPONSE:", response.status_code, response.http_version)
    print()

    response.raise_for_status()

    return str(response.url), response.content


def enrich(
    job: MudlarkJob,
    source_ref: str,
    digest: str,
    byte_size: int,
    retrieved_at: datetime,
) -> dict:

    return {
        "case": job.case,
        "name": job.name,
        "source_name": job.source_name,
        "source_ref": source_ref,
        "retrieved_at": retrieved_at.isoformat(),
        "byte_size": byte_size,
        "digest": digest,
        "licence": job.licence,
        "licence_url": str(job.licence_url),
        "transport": job.source.transport,
    }


def filing_code(job: MudlarkJob) -> str:
    return f"gb--{job.case}//{job.name}"


def store(data: bytes, job: MudlarkJob) -> tuple[Path, str, int]:
    digest = hashlib.sha256(data).hexdigest()
    byte_size = len(data)

    path = job.archive_root / job.case / job.source_name / f"{digest}.json"

    ts = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")

    if path.exists():
        print("┌─ ALREADY IN CUSTODY ──────────────────────────────────────")
        print(f"│ {filing_code(job)}")
        print(f"│ {ts.rjust(len(filing_code(job)))}")
        print("│")
        print(f"│ source   {job.source_name}")
        print(f"│ sha256   {digest[:16]}")
        print("│ [bold]⊬ held[/bold]   identical prior record on file")
        print("└──────────────────────────────────────────────────────")

    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

        print("┌─ ACQUISITION ─────────────────────────────────────────────")
        print(f"│ {filing_code(job)}")
        print(f"│ {ts.rjust(len(filing_code(job)))}")
        print("│")
        print(f"│ source   {job.source_name}")
        print(f"│ sha256   {digest[:16]}")
        print(f"│ [bold]⊢ filed[/bold]  {path}")
        print("└──────────────────────────────────────────────────────")

    return path, digest, byte_size


def record(entry: dict, path: Path, manifest: Path) -> None:
    manifest.parent.mkdir(parents=True, exist_ok=True)

    row = entry.copy()

    row["local_path"] = str(path)

    line = json.dumps(row)

    with manifest.open("a", encoding="utf-8") as f:
        f.write(line + "\n")

    print("┌─ MANIFEST ───────────────────────────────────────────")
    print(f"│ recorded {path.name}")
    print(f"│ ledger   {manifest}")
    print("└─────────────────────────────────────────────────")


def main(cfg_path: Path) -> None:
    job = load_config(cfg_path)

    if isinstance(job.source, HttpSource):
        with httpx.Client(headers=BASE_HEADERS) as client:
            source_ref, data = fetch(client, job.source)
    else:
        raise NotImplementedError(f"Unsupported transport: {job.source.transport}")

    retrieved_at = datetime.now(UTC)

    print(f"data: {type(data).__name__}, {data!r}")
    print(f"source_ref: {type(source_ref).__name__}, {source_ref!r}")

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

    print("stored exists?", path.exists())
    print("manifest exists?", manifest.exists())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m mudlark.main <config-path>")

    main(Path(sys.argv[1]))
