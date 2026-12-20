import errno
import hashlib
import json
import os
import stat
import sys
import tempfile
from collections.abc import Generator, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)
from rich.console import Console
from rich.text import Text

from mudlark.config import (
    ArchiveName,
    FileSource,
    HttpMethod,
    HttpSource,
    MudlarkJob,
    load_config,
)

console = Console(stderr=True, highlight=False)

BASE_HEADERS = {"User-Agent": "GroundBureau-Mudlark/0.1 (research; @groundbureau.net)"}

STREAM_CHUNK_BYTES = 1024 * 1024

ARCHIVE_SUFFIX = ".blob"
STAGE_PREFIX = ".stage-"
SCHEMA_VERSION = 1

OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


@dataclass(frozen=True)
class Custody:
    path: Path
    digest: str
    byte_size: int
    held: bool


@dataclass(frozen=True)
class Verified:
    path: Path
    digest: str


@dataclass(frozen=True)
class DigestMismatch:
    path: Path
    expected: str
    actual: str


@dataclass(frozen=True)
class Missing:
    path: Path


@dataclass(frozen=True)
class Unsupported:
    path: Path


@dataclass(frozen=True)
class SizeMismatch:
    path: Path
    expected: int
    actual: int


@dataclass(frozen=True)
class Orphan:
    path: Path


@dataclass(frozen=True)
class BadEntry:
    line: int
    reason: str


type VerificationResult = Verified | DigestMismatch

type ObjectFinding = (
    Verified | DigestMismatch | Missing | Unsupported | SizeMismatch
)

type Finding = ObjectFinding | Orphan | BadEntry

type SourceStream = tuple[str, Iterator[bytes], int | None]


class LedgerEntry(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )

    schema_version: int
    case: ArchiveName
    name: str
    source_name: ArchiveName

    transport: Literal["http", "file"]
    method: HttpMethod | None
    source_ref: str
    retrieved_at: str

    archive_key: str
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    byte_size: int = Field(ge=0)
    held: bool

    licence: str
    licence_url: AnyHttpUrl

    @field_validator("schema_version")
    @classmethod
    def supported_version(cls, v: int) -> int:
        if v != SCHEMA_VERSION:
            raise ValueError("unsupported schema version")

        return v

    @field_validator("retrieved_at")
    @classmethod
    def utc_timestamp(cls, v: str) -> str:
        timestamp = datetime.fromisoformat(v)

        if timestamp.utcoffset() != timedelta(0):
            raise ValueError("retrieval timestamp must be UTC")

        return v

    @field_validator("licence_url")
    @classmethod
    def public_licence(cls, v: AnyHttpUrl) -> AnyHttpUrl:
        if any(
            part is not None
            for part in (v.username, v.password, v.query, v.fragment)
        ):
            raise ValueError("unsanitised licence URL")

        return v

    @model_validator(mode="after")
    def valid_source(self) -> Self:
        ref = self.source_ref

        if self.transport == "http":
            if self.method is None:
                raise ValueError("missing HTTP method")

            url = AnyHttpUrl(ref)

            if any(
                part is not None
                for part in (url.username, url.password, url.query, url.fragment)
            ):
                raise ValueError("unsanitised source URL")

        else:
            if self.method is not None:
                raise ValueError("local source has an HTTP method")

            if ref in {"", ".", ".."} or any(c in ref for c in "/\\\0"):
                raise ValueError("invalid local filename")

        return self

# Acquisition.
class Timed:
    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = chunks
        self.retrieved_at: datetime | None = None

    def __iter__(self) -> Iterator[bytes]:
        yield from self._chunks
        self.retrieved_at = datetime.now(UTC)


def public_ref(url: str) -> str:
    parts = urlsplit(url)

    return urlunsplit(
        (
            parts.scheme,
            parts.netloc.rsplit("@", 1)[-1],
            parts.path,
            "",
            "",
        )
    )


@contextmanager
def fetch(
    client: httpx.Client,
    src: HttpSource,
) -> Generator[SourceStream, None, None]:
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
            raise RuntimeError("unexpected content encoding")

        length = response.headers.get("Content-Length")

        try:
            expected_size = int(length) if length is not None else None
        except ValueError:
            raise ValueError("invalid Content-Length") from None

        yield (
            public_ref(str(response.url)),
            response.iter_bytes(chunk_size=STREAM_CHUNK_BYTES),
            expected_size,
        )


@contextmanager
def open_local(
    src: FileSource,
) -> Generator[SourceStream, None, None]:
    path = src.path.expanduser()
    fd = os.open(path, OPEN_FLAGS)

    try:
        info = os.fstat(fd)

        if stat.S_ISDIR(info.st_mode):
            raise IsADirectoryError(path)

        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"not a regular file: {path}")

        console.print(Text(f"→ local     {path.name}"))

        with os.fdopen(fd, "rb", closefd=False) as f:
            chunks = iter(partial(f.read, STREAM_CHUNK_BYTES), b"")

            yield path.name, chunks, info.st_size

    finally:
        os.close(fd)


@contextmanager
def open_source(
    src: HttpSource | FileSource,
) -> Generator[SourceStream, None, None]:
    if isinstance(src, HttpSource):
        with (
            httpx.Client(headers=BASE_HEADERS) as client,
            fetch(client, src) as source,
        ):
            yield source

    else:
        with open_local(src) as source:
            yield source


# Filesystem ops.
def archive_directory(root: Path, relative: Path) -> Path:
    directory = root / relative

    if directory.resolve() != root.resolve() / relative:
        raise ValueError("redirected archive directory")

    return directory


def manifest_path(job: MudlarkJob) -> Path:
    directory = archive_directory(job.archive_root, Path(job.case))

    return directory / "manifest.jsonl"


def fsync_dir(path: Path) -> None:
    if os.name == "nt":
        return

    fd = os.open(path, os.O_RDONLY)

    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def check_object(
    path: Path,
    digest: str,
    size: int | None = None,
) -> ObjectFinding:
    try:
        fd = os.open(path, OPEN_FLAGS)

    except FileNotFoundError:
        return Missing(path)

    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            return Unsupported(path)

        raise

    try:
        info = os.fstat(fd)

        if not stat.S_ISREG(info.st_mode):
            return Unsupported(path)

        if size is not None and info.st_size != size:
            return SizeMismatch(path, size, info.st_size)

        with os.fdopen(fd, "rb", buffering=0, closefd=False) as f:
            actual = hashlib.file_digest(f, "sha256").hexdigest()

    finally:
        os.close(fd)

    if actual != digest:
        return DigestMismatch(path, digest, actual)

    return Verified(path, actual)


def store(
    chunks: Iterable[bytes],
    job: MudlarkJob,
    *,
    max_bytes: int | None = None,
    expected_size: int | None = None,
) -> Custody:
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

    directory = archive_directory(
        job.archive_root,
        Path(job.case) / job.source_name,
    )
    directory.mkdir(parents=True, exist_ok=True)

    h = hashlib.sha256()
    byte_size = 0

    # Stage with archive so publication stays on one filesystem.
    stage = tempfile.NamedTemporaryFile(
        "wb",
        dir=directory,
        prefix=STAGE_PREFIX,
        delete=False,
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

            stage.flush()
            os.fsync(stage.fileno())

        digest = h.hexdigest()
        path = directory / f"{digest}{ARCHIVE_SUFFIX}"

        try:
            os.link(stage_path, path)

        except FileExistsError:
            match check_object(path, digest, byte_size):
                case Verified():
                    held = True

                case SizeMismatch(expected=exp, actual=act):
                    raise RuntimeError(
                        f"archive size mismatch for {path}: expected {exp}, got {act}"
                    ) from None

                case DigestMismatch(expected=exp, actual=act):
                    raise RuntimeError(
                        f"digest mismatch for {path}: expected {exp}, got {act}"
                    ) from None

                case Unsupported():
                    raise RuntimeError(
                        f"archive entry is not a regular file: {path}"
                    ) from None

                case Missing():
                    raise RuntimeError(f"archive entry disappeared: {path}") from None
        else:
            held = False

    finally:
        stage_path.unlink(missing_ok=True)

    fsync_dir(directory)

    return Custody(path, digest, byte_size, held)


# Ledger.
def ledger_exists(manifest: Path) -> bool:
    try:
        info = manifest.lstat()
    except FileNotFoundError:
        return False

    if not stat.S_ISREG(info.st_mode):
        raise OSError(f"manifest is not a regular file: {manifest}")

    return True


def enrich(
    job: MudlarkJob,
    source_ref: str,
    c: Custody,
    retrieved_at: datetime,
) -> dict:
    src = job.source

    entry = LedgerEntry(
        schema_version=SCHEMA_VERSION,
        case=job.case,
        name=job.name,
        source_name=job.source_name,
        transport=src.transport,
        method=src.method if isinstance(src, HttpSource) else None,
        source_ref=source_ref,
        retrieved_at=retrieved_at.isoformat(),
        archive_key=c.path.relative_to(job.archive_root).as_posix(),
        digest=c.digest,
        byte_size=c.byte_size,
        held=c.held,
        licence=job.licence,
        licence_url=AnyHttpUrl(public_ref(str(job.licence_url))),
    )

    return entry.model_dump(mode="json")


def record(entry: dict, manifest: Path) -> None:
    manifest.parent.mkdir(parents=True, exist_ok=True)

    ledger_exists(manifest)

    line = (json.dumps(entry, allow_nan=False) + "\n").encode("utf-8")

    with manifest.open("a+b") as f:
        f.seek(0, os.SEEK_END)

        if f.tell():
            f.seek(-1, os.SEEK_END)

            if f.read(1) != b"\n":
                raise OSError("manifest has an unterminated final record")

        f.write(line)
        f.flush()
        os.fsync(f.fileno())

    fsync_dir(manifest.parent)


def parse_entry(raw: bytes, job: MudlarkJob) -> LedgerEntry:
    if not raw.endswith(b"\n"):
        raise ValueError("unterminated record")

    try:
        entry = LedgerEntry.model_validate_json(raw.decode("utf-8"))

    except UnicodeDecodeError:
        raise ValueError("invalid UTF-8") from None

    except ValidationError as e:
        reason = "; ".join(
            f"{'.'.join(map(str, err['loc']))}: {err['type']}"
            for err in e.errors(include_input=False)
        )

        raise ValueError(reason) from None

    if entry.case != job.case:
        raise ValueError("case mismatch")

    expected_key = f"{entry.case}/{entry.source_name}/{entry.digest}{ARCHIVE_SUFFIX}"

    if entry.archive_key != expected_key:
        raise ValueError("archive key mismatch")

    return entry


# Verification.
def verify_manifest(job: MudlarkJob) -> Iterator[Finding]:
    checked: dict[tuple[Path, str, int], ObjectFinding] = {}
    seen: set[Path] = set()

    manifest = manifest_path(job)
    case_dir = manifest.parent

    f = manifest.open("rb") if ledger_exists(manifest) else BytesIO()

    with f:
        for n, raw in enumerate(f, 1):
            try:
                entry = parse_entry(raw, job)

                directory = archive_directory(
                    job.archive_root,
                    Path(entry.case) / entry.source_name,
                )

            except ValueError as e:
                yield BadEntry(n, str(e))
                continue

            path = directory / f"{entry.digest}{ARCHIVE_SUFFIX}"
            seen.add(path)

            ident = (path, entry.digest, entry.byte_size)

            if ident not in checked:
                checked[ident] = check_object(
                    path,
                    entry.digest,
                    entry.byte_size,
                )

            yield checked[ident]

    if not case_dir.exists():
        return

    for directory in sorted(case_dir.iterdir()):
        if directory.is_symlink():
            yield Unsupported(directory)
            continue

        if not directory.is_dir():
            continue

        for path in sorted(directory.glob(f"*{ARCHIVE_SUFFIX}")):
            if path not in seen:
                yield Orphan(path)


# Terminal.
def filing_code(job: MudlarkJob) -> str:
    return f"gb--{job.case}//{job.name}"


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


def show_custody(job: MudlarkJob, c: Custody, retrieved_at: datetime) -> None:
    timestamp = retrieved_at.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")

    title = " IN CUSTODY" if c.held else " ACQUISITION"
    status = "⊬ held" if c.held else "⊢ filed"

    if console.is_terminal:
        title = title.ljust(max(16, console.width // 2))

    console.print(f"[bold]↓ touchdown. {c.byte_size:,} bytes[/bold]")
    console.print()
    console.print(Text(title, style="reverse"))
    console.print("│")

    print_wrapped("│  ", Text(filing_code(job), style="bold"))
    print_wrapped("│  ", Text(timestamp, style="bold"))

    console.print("│")

    for label, value in (
        ("source", job.source_name),
        ("sha256", f"{c.digest[:16]}…"),
        ("size", f"{c.byte_size:,} B"),
    ):
        print_wrapped(f"│  {label:<10}", Text(value))

    console.print("│")
    console.print(f"└─ [bold]{status}[/bold]")


def show_ledger(entry: dict, manifest: Path) -> None:
    title = " LEDGER //"

    if console.is_terminal:
        half = max(16, console.width // 2)
        title = " LEDGER".ljust(half - 3) + "// "

    console.print()
    console.print(Text(title, style="reverse"))

    print_wrapped(
        Text.assemble("│  ", ("recorded", "bold"), "  "),
        Text(Path(entry["archive_key"]).name),
    )

    print_wrapped(
        "└─ +1",
        Text(f" / {manifest}.", style="dim"),
    )


def audit(cfg_path: Path) -> int:
    job = load_config(cfg_path)
    manifest = manifest_path(job)

    complete = problems = 0
    objects: set[Path] = set()

    absent = not ledger_exists(manifest)

    if absent:
        console.print("no ledger on file")

    if not absent and not complete and not problems:
        console.print("ledger is empty")

    console.print()

    for finding in verify_manifest(job):
        if isinstance(finding, Verified):
            complete += 1
            objects.add(finding.path)
            continue

        console.print(finding)
        problems += 1

    title = " VERIFICATION"

    if console.is_terminal:
        title = title.ljust(max(16, console.width // 2))

    console.print(Text(title, style="reverse"))

    failed = bool(problems or absent or not complete)

    status = "⊬ inspect" if failed else "⊢ verified"
    summary = (
        f"{complete:,} events / {len(objects):,} objects"
        if not failed
        else f"{complete:,} ok / {problems:,} findings"
    )

    print_wrapped(
        Text.assemble("└─ ", (status, "bold"), "  "),
        Text(summary, style="dim"),
    )

    return int(failed)


def main(cfg_path: Path) -> None:
    job = load_config(cfg_path)
    src = job.source
    manifest = manifest_path(job)

    with open_source(src) as (source_ref, chunks, expected_size):
        timed = Timed(chunks)

        custody = store(
            timed,
            job,
            max_bytes=src.max_bytes,
            expected_size=expected_size,
        )

    retrieved_at = timed.retrieved_at

    if retrieved_at is None:
        raise RuntimeError("store returned without exhausting input")

    try:
        entry = enrich(job, source_ref, custody, retrieved_at)
        record(entry, manifest)

    except(OSError, ValueError):
        console.print()
        console.print("object retained / ledger write uncertain")
        console.print(Text(custody.path.relative_to(job.archive_root).as_posix()))
        raise

    show_custody(job, custody, retrieved_at)
    show_ledger(entry, manifest)


if __name__ == "__main__":
    try:
        match sys.argv[1:]:
            case ["verify", cfg]:
                sys.exit(audit(Path(cfg)))

            case [cfg] if cfg != "verify":
                main(Path(cfg))

            case _:
                sys.exit("Usage: python -m mudlark.main [verify] <config-path>")

    except httpx.HTTPError as e:
        sys.exit(f"HTTP transfer failed: {type(e).__name__}")

    except ValidationError:
        sys.exit("invalid configuration / ledger fields")

    except OSError as e:
        sys.exit(
            f"{type(e).__name__}: {e}"
        )  # Remove when public, local diagnostics will print archive path

    except (ValueError, RuntimeError) as e:
        sys.exit(str(e))
