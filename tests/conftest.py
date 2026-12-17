from pathlib import Path

import pytest

from mudlark.config import MudlarkJob


# Disposable Babylon job (sandboxed).
@pytest.fixture
def job(tmp_path: Path) -> MudlarkJob:
    return MudlarkJob.model_validate(
        {
            "case": "babylon",
            "name": "orford",
            "source_name": "environment-agency",
            "licence": "OGL-UK-3.0",
            "licence_url": (
                "https://www.nationalarchives.gov.uk/"
                "doc/open-government-licence/version/3/"
            ),
            "source": {
                "transport": "http",
                "url": "https://example.test/readings",
            },
            "archive_root": tmp_path / "archive",
        }
    )
