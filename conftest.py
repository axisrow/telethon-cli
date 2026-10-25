"""Point test imports at the local src/ tree instead of the installed copy."""
import json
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


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path, monkeypatch):
    """Keeps os.environ-based flows away from the developer's real user config."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))


def _write_user_config(tmp_path, payload):
    config_dir = tmp_path / "xdg" / "telethon-cli"
    config_dir.mkdir(parents=True)
    path = config_dir / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _user_config_environ(tmp_path, **extra):
    environ = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    environ.update(extra)
    return environ
