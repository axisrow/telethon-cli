"""Point test imports at the local src/ tree instead of the installed copy."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "src"))


@pytest.fixture
def project_root(tmp_path, monkeypatch):
    """A throwaway project root (cwd + planted pyproject.toml)."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("", encoding="utf-8")
    return tmp_path
