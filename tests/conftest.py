import pytest

from mudlark.config import MudlarkJob


@pytest.fixture
def job(tmp_path):
    return MudlarkJob.model_validate(
        {
            "case": "demo",
            "name": "readings",
            "source_name": "ea",
            "licence": "OGL-UK-3.0",
            "licence_url": "https://example.org/licence",
            "archive_root": tmp_path / "archive",
            "source": {
                "transport": "http",
                "method": "GET",
                "url": "https://example.org/readings",
                "max_bytes": 16 * 1024 * 1024,
            },
        }
    )
