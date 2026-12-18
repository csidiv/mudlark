import hashlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Generator, Iterable, Iterator
from contextlib import ExitStack, contextmanager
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
STREAM_CHUNK_BYTES = 1024 * 1024

ARCHIVE_SUFFIX = ".json"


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


# Capture retrival completion before archive publication.
class Timed:
    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = chunks
        self.retrieved_at: datetime | None = None

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks
        self.retrieved_at = datetime.now(UTC)


# Keep wrapped values inside slip.
def print_wrapped(prefix: str | Text, value: Text) -> None:
    if isinstance(prefix, str):
        prefix = Text(prefix)

    if not console.is_terminal:
        console.print(Text.assemble(prefix, value), soft_wrap=True)
        return

    continuation = "│" if prefix.plain.startswith("│") else " "
    continuation = continuation.ljust(prefix.cell_len)

    width = max(1, console.width - prefix.cell_len)

    for i, line in enumerate(value.wrap(console, width, overflow="fold")):
        console.print(
            Text.assemble(
                prefix if i == 0 else continuation,
                line,
            )
        )


@contextmanager
def fetch(
    client: httpx.Client,
    src: HttpSource,
) -> Generator[tuple[str, Iterator[bytes], int | None], None, None]:
    console.print(f"→ request     {src.method}")

    with ExitStack() as stack:
        with console.status("digging", spinner="bouncingBall"):
            response = stack.enter_context(
                client.stream(
                    src.method,
                    str(src.url),
                    params=src.params or None,
                    headers={"Accept-Encoding": "identity"},
                    timeout=src.timeout_s,
                    follow_redirects=src.follow_redirects,
                )
            )

        console.print(
            Text.assemble(
                f"← response     {response.status_code}",
                (f" / {response.http_version}", "dim"),
            )
        )

        if response.status_code != 200:
            raise RuntimeError(f"HTTP request failed: {response.status_code}")

        encoding = response.headers.get("Content-Encoding", "identity").lower()

        if encoding != "identity":
            raise RuntimeError(f"unexpected content encoding: {encoding}")

        length = response.headers.get("Content-Length")
        expected_size = int(length) if length is not None else None

        yield (
            str(response.url),
            response.iter_bytes(chunk_size=STREAM_CHUNK_BYTES),
            expected_size,
        )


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


# Hash existing material.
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


def store(
    chunks: Iterable[bytes],
    job: MudlarkJob,
    *,
    max_bytes: int | None = None,
    expected_size: int | None = None,
) -> tuple[Path, str, int]:
    if max_bytes is not None and max_bytes < 0:
        raise ValueError("max_bytes cannot be negative")

    if expected_size is not None and expected_size < 0:
        raise ValueError("expected_size cannot be negative")

    if (
        max_bytes is not None
        and expected_size is not None
        and expected_size > max_bytes
    ):
        raise ValueError(f"input exceeds {max_bytes} bytes")

    directory = job.archive_root / job.case / job.source_name
    directory.mkdir(parents=True, exist_ok=True)

    h = hashlib.sha256()
    byte_size = 0

    # Stage with archive so publication stays on one filesystem.
    stage = tempfile.NamedTemporaryFile(
        "wb", dir=directory, prefix=".stage-", delete=False
    )
    stage_path = Path(stage.name)

    try:
        with stage:
            for chunk in chunks:
                n = len(chunk)

                if max_bytes is not None and byte_size + n > max_bytes:
                    raise ValueError(f"input exceeds {max_bytes} bytes")

                if stage.write(chunk) != n:
                    raise OSError(f"short write to {stage_path}")

                h.update(chunk)
                byte_size += n

        if expected_size is not None and byte_size != expected_size:
            raise ValueError(
                f"size mismatch: expected {expected_size}, got {byte_size}"
            )

        console.print(f"[bold]↓ touchdown. {byte_size:,} bytes[/bold]")

        # Determine permanent archival address once input is exhausted.
        digest = h.hexdigest()
        path = directory / f"{digest}{ARCHIVE_SUFFIX}"

        # Publish without replacing anything in custody.
        try:
            os.link(stage_path, path)

        except FileExistsError:
            info = path.lstat()

            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError(
                    f"archive entry is not a regular file: {path}"
                ) from None

            if info.st_size != byte_size:
                raise RuntimeError(
                    f"archive size mismatch for {path}: "
                    f"expected {byte_size}, got {info.st_size}"
                ) from None

            result = verify_digest(path, digest)

            if isinstance(result, DigestMismatch):
                raise RuntimeError(
                    f"digest mismatch for {result.path}: "
                    f"expected {result.expected}, got {result.actual}"
                ) from None

            held = True

        else:
            held = False

    finally:
        stage_path.unlink(missing_ok=True)

    timestamp = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")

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
    src = job.source

    if not isinstance(src, HttpSource):
        raise NotImplementedError(f"unsupported transport: {src.transport}")

    with httpx.Client(headers=BASE_HEADERS) as client:
        with fetch(client, src) as (source_ref, chunks, expected_size):
            timed = Timed(chunks)

            path, digest, byte_size = store(
                timed,
                job,
                max_bytes=src.max_bytes,
                expected_size=expected_size,
            )

    retrieved_at = timed.retrieved_at

    if retrieved_at is None:
        raise RuntimeError("store returned without exhausting input")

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
