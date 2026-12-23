import argparse
import json
import os
import shutil
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import httpx
from pydantic import ValidationError
from rich.console import Console
from rich.text import Text

from mudlark.config import load_config
from mudlark.main import AppendUncertain, RetainedError, audit, run

out = Console(highlight=False, markup=False)
err = Console(stderr=True, highlight=False, markup=False)

def release_version() -> str:
    try:
        return version("mudlark")
    except PackageNotFoundError:
        return "0.1.0+checkout"

def args() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mudlark",
        description="a general purpose utility for people who dig",
        epilog="ground-bureau / research & development",
    )

    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {release_version()}",
    )

    commands = parser.add_subparsers(dest="command", required=True)

    collect = commands.add_parser("collect", help="acquire source material")

    collect.add_argument(
        "--config",
        type=Path,
        required=True
    )

    collect.add_argument("--json", action="store_true")

    verify = commands.add_parser("verify", help="check the collection against the ledger")

    verify.add_argument(
        "--archive-root",
        type=Path,
        required=True
    )

    verify.add_argument("--case", required=True)

    verify.add_argument("--json",  action="store_true")

    probe = commands.add_parser(
        "probe",
        help="inspect the contents of a ZIP",
        description="identify the individual files within a ZIP without extracting them to disk"
    )

    probe.add_argument(
        "path",
        type=Path,
        metavar="delivery",
        help="original ZIP or archived blob",
    )

    probe.add_argument(
        "--json",
        action="store_true",
        help="print the inventory as json",
    )

    return parser

FINDINGS = {
    "missing-ledger": "missing ledger",
    "empty-ledger": "empty ledger",
    "bad-entry": "bad entry",
    "DigestMismatch": "digest mismatch",
    "SizeMismatch": "size mismatch",
    "Missing": "missing",
    "Unsupported": "unsupported",
    "Orphan": "orphan",
    "StaleStage": "stale stage",
}

def heading(title: str) -> None:
    if not out.is_terminal:
        out.print(title)
        return

    width = min(out.width, 64)
    label = f" {title} "
    bar = label.ljust(max(len(label), width - 2)) + "//"

    out.print(Text(bar, style="reverse"))

def field(label: str, value: str) -> None:
    prefix = f" │ {label:<11}"
    line = Text(prefix, style="dim")

    line.append(value, style="not dim")

    out.print(line)

def short_digest(digest: str) -> str:
    return f"{digest[:8]}...{digest[-8:]}"

def byte_size(n: int) -> str:
    if n < 1024:
        return f"{n:,} B"

    size = float(n)

    for unit in ("KiB", "MiB", "GiB", "TiB", "PiB"):
        size /= 1024

        if size < 1024 or unit == "PiB":
            return f"{n:,} B ({size:.2f} {unit})"

    return f"{n:,} B"

def fail(message: str, detail: str = "", code: int = 1) -> int:
    line = Text.assemble(
        (" ⊬ ", "bold"),
        message,
    )

    if detail:
        line.append(f" // {detail}", style="dim")

    err.print(line)

    return code

def shown(name: str) -> str:
    return name if name.isprintable() else ascii(name)[1:-1]

def receipt(entry: dict) -> None:
    status = "held" if entry["held"] else "filed"
    heading("LEDGER")

    out.print(Text(f" gb--{entry['case']}", style="dim"))
    out.print(Text(f" {entry['name']}"))
    out.print()

    field("source", entry["source_name"])
    field(status, byte_size(entry["byte_size"]))
    field("sha256", short_digest(entry["digest"]))

    out.print(Text(" │", style="dim"))

    out.print(
        Text.assemble(
            (" └─ ", "dim"),
            ("recorded", "bold"),
            ("  +1", "dim"),
        )
    )

def verification(result: dict) -> None:
    findings = result["findings"]

    heading("ON RECORD")

    out.print(Text(f" gb--{result['case']}", style="dim"))
    out.print()

    field("entries" if result["ok"] else "verified", f"{result['events']:,}")
    field("originals" if result["ok"] else "objects ok", f"{result['objects']:,}")
    field("findings", f"{len(findings):,}")

    out.print(Text(" │", style="dim"))

    if result["ok"]:
        out.print(
            Text.assemble(
                (" └─ ", "dim"),
                ("⊢ verified", "bold"),
            )
        )

        return

    for finding in findings:
        kind = finding["kind"]
        label = FINDINGS.get(kind, kind)

        match kind:
            case "missing-ledger":
                detail = "no ledger on file"

            case "empty-ledger":
                detail = "no entries"

            case "bad-entry":
                detail = f"line {finding['line']} / {finding['reason']}"

            case _:
                detail = finding.get("key", "")

        out.print(
            Text.assemble(
                (" ├─ ", "dim"),
                (f"{label:<16}", "bold"),
                Text(detail),
            )
        )

    out.print(Text(" │", style="dim"))

    out.print(
        Text.assemble(
            (" └─ ", "dim"),
            ("⊬ inspect", "bold"),
            (f"  {len(findings)} outstanding", "dim")

        )
    )

def probe_archive(path: Path, machine: bool) -> int:
    binary = shutil.which("mudlark-probe")

    if binary is None:
        return fail("probe not installed", "make install, and check ~/.local/bin is on PATH")

    result = subprocess.run(
        [binary, str(path)],
        capture_output=True,
        check=False
    )

    if result.returncode:
        reason = result.stderr.decode("utf-8", errors="replace").strip()

        if not reason.isprintable() or len(reason) > 120:
            reason = ""

        return fail("inventory incomplete", reason)

    try:
        entries = [
            json.loads(line)
            for line in result.stdout.splitlines()
        ]

        for entry in entries:
            if(
                not isinstance(entry, dict)
                or not isinstance(entry.get("name"), str)
                or not isinstance(entry.get("digest"), str)
                or type(entry.get("byte_size")) is not int
                or entry["byte_size"] < 0
            ):
                return fail("malformed inventory")

        total = sum(entry["byte_size"] for entry in entries)

    except (UnicodeError, json.JSONDecodeError, KeyError, TypeError):
        return fail("malformed inventory")

    if not entries:
        return fail("no inventory returned")

    inventory = {
        "members": len(entries),
        "byte_size": total,
        "entries": entries,
    }

    if machine:
        print(json.dumps(inventory, allow_nan=False), flush=True)
        return 0

    heading("CONTENTS")

    out.print(Text(f" {shown(path.name)}", style="dim"))
    out.print()

    for position, entry in enumerate(entries, 1):
        name = shown(entry["name"])
        digest = short_digest(entry["digest"])
        size = entry["byte_size"]

        out.print(
            Text.assemble(
                (f"   {position:02}   ", "dim"),
                Text(name),
            )
        )

        out.print(
            Text(
                f"        {byte_size(size)}   {digest}",
                style="dim",
            )
        )

        out.print()

    count = len(entries)
    noun = "member" if count == 1 else "members"

    out.print(
        Text.assemble(
            (" └─ ", "dim"),
            (f"{count} {noun}", "bold"),
            (f"    {byte_size(total)}", "dim"),
        )
    )

    return 0

def main(argv: list[str] | None = None) -> int:
    try:
        opts = args().parse_args(argv)

        match opts.command:
            case "collect":
                entry = run(load_config(opts.config))

                if opts.json:
                    print(json.dumps(entry, allow_nan=False), flush=True)
                else:
                    receipt(entry)

                return 0

            case "verify":
                report = audit(opts.archive_root, opts.case)

                if opts.json:
                    print(json.dumps(report, allow_nan=False), flush=True)
                else:
                    verification(report)

                return int(not report["ok"])

            case "probe":
                return probe_archive(opts.path, opts.json)

        return 2

    except KeyboardInterrupt:
        return fail("interrupted", "check ledger before retrying", 130)

    except BrokenPipeError:
        with open(os.devnull, "w") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())

        return 1

    except AppendUncertain as exc:
        return fail("entry unconfirmed / check ledger", exc.key)

    except RetainedError as exc:
        return fail("original in custody / check ledger", exc.key)

    except ValidationError:
        return fail("invalid job or ledger entry")

    except httpx.TimeoutException:
        return fail("transfer timed out")

    except httpx.HTTPError as exc:
        return fail("transfer failed", type(exc).__name__)

    except FileNotFoundError:
        return fail("file not found")

    except PermissionError:
        return fail("permission denied")

    except OSError as exc:
        return fail("filesystem error", exc.strerror or type(exc).__name__)

    except (ValueError, RuntimeError) as exc:
        return fail("operation failed", type(exc).__name__)


if __name__ == "__main__":
    raise SystemExit(main())
