from typing import Protocol

# import httpx from pydantic import BaseModel

BASE_HEADERS = {
    "User-Agent": "GroundBureau-Collector/0.1 (research; @groundbureau.net)"
}


class Selector(Protocol):
    def fetch(self, config: BaseModel, headers: dict[str, str]) -> bytes | None:
        pass


import subprocess
from .config import (
    ApiSelectorConfig,
    load_config,
    # , resolve_auth,
)


class ApiSelector:
    def fetch(
        self,
        url: str,
        headers: dict[str, str],
    ) -> bytes | None:

        command = [
            "curl",
            "-4",
            "-sS",
        ]

        for key, value in headers.items():
            command.extend(
                [
                    "-H",
                    f"{key}: {value}",
                ]
            )

        print("REQUEST:", repr(url))
        command.append(url)

        print("COMMAND", command)

        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
        )

        return result.stdout

from .config import (
    CollectorConfig,
    ApiSelectorConfig,
    ProvenanceConfig,
    TimeFieldConfig,
)

from datetime import (
    datetime,
    timezone,
)

import hashlib
import json


def enrich(
    content: bytes,
    config: CollectorConfig,
    source_ref: str,
) -> dict:

    return {
        "label": config.source.name,
        "source_ref": source_ref,
        # later, FileSelector may require file name/path (from YAML)
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "byte_size": len(content),
        "checksum": hashlib.sha256(content).hexdigest(),
        "licence": config.provenance.licence,
        "licence_name": config.source.licence_name,
        "case": config.case,
        "selector_type": config.source.selector_type,
    }

# Store
from pathlib import Path
from rich import print


def _filing_code(config) -> str:
    return f"gb--{config.case}//{config.source.name}"


def store(
    content: bytes,
    config: CollectorConfig,
) -> Path:

    checksum = hashlib.sha256(content).hexdigest()

    archive_dir = Path(config.storage["archive_root"])
    archive_file = Path(
        archive_dir / config.case / f"{config.source.name}" / f"{checksum}_test.json"
    )

    ts = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")

    if archive_file.exists():
        print(f"┌─ ALREADY IN CUSTODY ────────────────────────")
        print(f"│ {_filing_code(config)}")
        print(f"│ {ts}")
        print(f"|")
        print(f"│ source   {config.source.name}")
        print(f"│ sha256   {checksum[:16]}")
        print(f"│ [bold]⊬ held[/bold]   identical prior record on file")
        print(f"└─────────────────────────────────────────────")
    else:
        archive_file.parent.mkdir(parents=True, exist_ok=True)
        archive_file.write_bytes(content)

        ts = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        print(f"┌─ ACQUISITION ────────────────────")
        print(f"│ {_filing_code(config)}")
        print(f"│ {ts}")
        print(f"|")
        print(f"│ source   {config.source.name}")
        print(f"│ sha256   {checksum[:16]}")
        print(f"│ [bold]⊢ filed[/bold]  {archive_file}")
        print(f"└──────────────────────────────────")

        archive_file.parent.mkdir(parents=True, exist_ok=True)
        archive_file.write_bytes(content)

    return archive_file


# Record (append provenance entry, describing 'Store' artefact)
def record(
    entry: dict,
    stored_path: Path,
    manifest_path: Path,
) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    record_entry = entry.copy()
    record_entry["local_path"] = str(stored_path)

    entry_json_str = json.dumps(record_entry)

    with manifest_path.open("a", encoding="utf-8") as f:
        f.write(entry_json_str + "\n")

    print(f"┌─ MANIFEST ───────────────────────")
    print(f"│ recorded {stored_path.name}")
    print(f"│ ledger   {manifest_path}")
    print(f"└──────────────────────────────────")


# Dispatch (the orchestration: config → selector → pipeline) 
SELECTORS: dict[str, type[Selector]] = {
    "api": ApiSelector(),
}

def main() -> None:
    config = load_config("configs/yamls/babylon-ea-flood-monitoring.yaml")

    selector = SELECTORS[config.source.selector_type]

    selected_stations = config.collection_test["stations"]

    selected_measure_ids = []

    for station in config.stations:
        if station["name"] not in selected_stations:
            continue

        print(f"Selected {station['name']} for fetch...")

        selected_measure_ids.append(station["measure"]["id"])

    base_url = config.source.base_url
    endpoint = config.endpoints["latest_readings"]
    params = config.collection_test["params"]

    url = base_url + endpoint

    query_parts = []

    for key, value in params.items():
        if value == "":
            query_parts.append(key)
        else:
            query_parts.append(f"{key}={value}")

    if query_parts:
        url = f"{url}?{'&'.join(query_parts)}"

    data = selector.fetch(
        url,
        BASE_HEADERS,
    )
    payload = json.loads(data)

    selected_items = []
    for item in payload["items"]:
        measure_url = item["measure"]
        measure_id = measure_url.rsplit("/", 1)[-1]
        if measure_id in selected_measure_ids:
            selected_items.append(item)

    print(selected_items)

    entry = enrich(data, config, url)

    stored_path = store(data, config)

    archive_root = Path(config.storage["archive_root"])
    # change after collection_test
    manifest_path = archive_root / config.case / "manifest_test.jsonl"

    record(entry, stored_path, manifest_path)

    print("stored_path:", stored_path)
    print("stored exists:", stored_path.exists())
    print("manifest_path:", manifest_path)
    print("manifest exists:", manifest_path.exists())


if __name__ == "__main__":
    main()
