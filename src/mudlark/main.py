import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from rich.console import Console
from rich.text import Text

from mudlark.config import HttpSource, MudlarkJob, load_config

console = Console(stderr=True, highlight=False)

BASE_HEADERS = {"User-Agent": "GroundBureau-Mudlark/0.1 (research; @groundbureau.net)"}

HASH_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Verified:
    path: Path
    digest: str


@dataclass(frozen=True)
class DigestMismatch:
    path: Path
    expected: str
    actual: str


type VerificationResult = Verified | DigestMismatch


# Text wrapping function for terminal multiplexer planes
def print_wrapped(prefix: str | Text, value: Text) -> None:
    if isinstance(prefix, str):
        prefix = Text(prefix)

    if not console.is_terminal:
        console.print(Text.assemble(prefix, value), soft_wrap=True)
        return

    continuation = "|" if prefix.plain.startswith("|") else " "
    continuation = continuation.ljust(prefix.cell_len)

    width = max(1, console.width - prefix.cell_len)

    for i, line in enumerate(value.wrap(console, width, overflow="fold")):
        console.print(
            Text.assemble(
                prefix if i == 0 else continuation,
                line,
            )
        )


def fetch(client: httpx.Client, src: HttpSource) -> tuple[str, bytes]:
    request = client.build_request(
        src.method,
        str(src.url),
        params=src.params or None,
        timeout=src.timeout_s,
    )

    console.print(f"→ request     {request.method}")

    with console.status("digging", spinner="bouncingBall"):
        response = client.send(request, follow_redirects=src.follow_redirects)

    console.print(
        Text.assemble(
            f"← response     {response.status_code}",
            (f" / {response.http_version}", "dim"),
        )
    )

    print()

    try:
        response.raise_for_status()
    except httpx.HTTPStatusError:
        raise RuntimeError(f"HTTP request failed: {response.status_code}") from None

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


def hash_file(path: Path) -> str:
    h = hashlib.sha256()

    with path.open("rb") as source:
        while chunk := source.read(HASH_CHUNK_BYTES):
            h.update(chunk)

    return h.hexdigest()


def verify_digest(path: Path, expected: str) -> VerificationResult:
    actual = hash_file(path)
    if actual != expected:
        return DigestMismatch(path=path, expected=expected, actual=actual)
    return Verified(path=path, digest=actual)


def store(data: bytes, job: MudlarkJob) -> tuple[Path, str, int]:
    digest = hashlib.sha256(data).hexdigest()
    byte_size = len(data)

    path = job.archive_root / job.case / job.source_name / f"{digest}.json"

    timestamp = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")

    held = path.exists()

    if held:
        if path.stat().st_size != byte_size:
            raise RuntimeError(f"archive size mismatch: {path}")

        match verify_digest(path, digest):
            case DigestMismatch(path=p, expected=exp, actual=act):
                raise RuntimeError(
                    f"digest mismatch for {p}: expected {exp}, got {act}"
                )

            case Verified():
                pass

    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    title = " IN CUSTODY" if held else " ACQUISITION"
    status = "⊬ held" if held else "⊢ filed"

    if console.is_terminal:
        title = title.ljust(max(16, console.width // 2))

    console.print()
    console.print(Text(title, style="reverse"))
    console.print("│")

    print_wrapped("│  ", Text(filing_code(job), style="bold"))
    print_wrapped("│  ", Text(timestamp, style="bold"))

    console.print("│")

    for label, value in (
        ("source", job.source_name),
        ("sha256", f"{digest[:16]}…"),
        ("size", f"{byte_size:,} B"),
    ):
        print_wrapped(f"│  {label:<10}", Text(value))

    console.print("│")
    console.print(f"└─ [bold]{status}[/bold]")

    return path, digest, byte_size


def record(entry: dict, path: Path, manifest: Path) -> None:
    manifest.parent.mkdir(parents=True, exist_ok=True)

    row = entry.copy()
    row["local_path"] = str(path)

    line = json.dumps(row)

    with manifest.open("a", encoding="utf-8") as f:
        f.write(line + "\n")

    title = " LEDGER //"

    if console.is_terminal:
        half = max(16, console.width // 2)
        title = " LEDGER".ljust(half - 3) + "// "

    console.print()
    console.print(Text(title, style="reverse"))

    print_wrapped(
        Text.assemble("│  ", ("recorded", "bold"), "  "),
        Text(path.name),
    )

    print_wrapped(
        "└─ +1",
        Text(f" / {manifest}.", style="dim"),
    )


def main(cfg_path: Path) -> None:
    job = load_config(cfg_path)

    if isinstance(job.source, HttpSource):
        with httpx.Client(headers=BASE_HEADERS) as client:
            source_ref, data = fetch(client, job.source)
    else:
        raise NotImplementedError(f"unsupported transport: {job.source.transport}")

    retrieved_at = datetime.now(UTC)

    console.print(
        f"[bold]↓ touchdown. {len(data):,} bytes[/bold]",
    )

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


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m mudlark.main <config-path>")

    main(Path(sys.argv[1]))
