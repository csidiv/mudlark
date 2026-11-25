import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from mudlark.main import select_readings

Item = dict[str, Any]

FIXTURE = Path(__file__).parent / "fixtures" / "ea-readings.json"

WANTED = [
    "L2007-level-tidal_level-i-15_min-mAOD",
    "E21563-level-tidal_level-i-15_min-mAOD",
    "0006-level-tidal_level-i-15_min-mAOD",
]


def load_items() -> list[Item]:
    """Load a fresh list of synthetic EA readings."""
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["items"]


def test_matches() -> None:
    """Select requested readings in source order, retaining duplicates."""
    items = load_items()
    got = select_readings(items, WANTED)

    expected_indices = (0, 1, 3, 4)
    expected = [items[i]["@id"] for i in expected_indices]

    assert items[0]["measure"] == items[1]["measure"]
    assert items[0]["@id"] != items[1]["@id"]
    assert [r["@id"] for r in got] == expected

    for i, item in enumerate(items):
        print(i, item["measure"].rsplit("/", 1)[-1])


def test_identity() -> None:
    """Return a new list without mutating the input."""
    items = load_items()
    before = deepcopy(items)

    got = select_readings(items, WANTED)

    expected_indices = (0, 1, 3, 4)

    assert items == before
    assert got is not items

    assert len(got) == len(expected_indices)
    assert all(got[i] is items[j] for i, j in enumerate(expected_indices))


@pytest.mark.parametrize(
    ("items", "wanted_ids"),
    [
        pytest.param([], ["M1"], id="no_items"),
        pytest.param([{"measure": "/M1"}], [], id="no_wanted_ids"),
        pytest.param([{"measure": "/M2"}], ["M1"], id="no_matches"),
    ],
)
def test_returns_empty(items: list[Item], wanted_ids: list[str]) -> None:
    """Return no readings for empty and unmatched inputs."""
    assert select_readings(items, wanted_ids) == []


def test_missing_measures() -> None:
    """Raise KeyError when returned reading has no measure field."""
    with pytest.raises(KeyError, match="measure"):
        select_readings([{"value": 1.253}], WANTED)
