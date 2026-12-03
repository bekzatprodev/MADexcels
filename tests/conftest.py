import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


def need(path: Path) -> Path:
    if not path.exists():
        pytest.skip(f"нет файла {path}")
    return path


def pytest_collection_modifyitems(items):
    """Тесты из tests/real/ получают метку real: `pytest -m "not real"` — только быстрые синтетические."""
    for item in items:
        if "real" in Path(str(item.fspath)).parts:
            item.add_marker(pytest.mark.real)
