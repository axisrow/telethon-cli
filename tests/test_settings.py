import argparse
import json
from pathlib import Path

import pytest

from telethon_cli import app
from telethon_cli.errors import CLIError
from telethon_cli.serialization import materialize_payload
from telethon_cli.settings import (
    ProjectSettings,
    get_settings_path,
    load_project_settings,
    load_user_config,
    save_project_settings,
    user_config_path,
)


class _NonInteractiveStdin:
    def isatty(self):
        return False

    def readline(self):
        return ""


def test_enabling_developer_mode_requires_explicit_consent(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app.sys, "stdin", _NonInteractiveStdin())

    with pytest.raises(CLIError, match="requires explicit confirmation"):
        app._handle_settings_developer_mode(
            argparse.Namespace(
                enable=True,
                disable=False,
                accept_dangerous_features=False,
            )
        )


def test_developer_mode_is_saved_at_project_root(monkeypatch, tmp_path):
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    worktree = project_root / "nested"
    worktree.mkdir()
    monkeypatch.chdir(worktree)

    result = app._handle_settings_developer_mode(
        argparse.Namespace(
            enable=True,
            disable=False,
            accept_dangerous_features=True,
        )
    )

    assert result["developer_mode"] is True
    assert get_settings_path(worktree) == project_root / ".telethon-cli.json"
    assert load_project_settings(worktree).developer_mode is True


def test_call_requires_developer_mode(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="call is disabled until developer mode is enabled"):
        app._handle_call(argparse.Namespace(target="telethon.utils.parse_phone"))


def test_registry_project_requires_developer_mode(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="registry project is disabled until developer mode is enabled"):
        app._handle_registry_project(argparse.Namespace(prefix=None))


def test_materialize_payload_requires_developer_mode(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(CLIError, match="developer mode is enabled"):
        materialize_payload({"$ref": "telethon.utils.parse_phone"})


def test_materialize_payload_allows_ref_when_developer_mode_is_enabled(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    save_project_settings(ProjectSettings(developer_mode=True), tmp_path)

    resolved = materialize_payload({"$ref": "telethon.utils.parse_phone"})

    assert resolved.__name__ == "parse_phone"


# --- user config ------------------------------------------------------------


def _write_user_config(tmp_path, payload):
    config_dir = tmp_path / "xdg" / "telethon-cli"
    config_dir.mkdir(parents=True)
    path = config_dir / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_user_config_path_respects_xdg_config_home():
    path = user_config_path({"XDG_CONFIG_HOME": "/custom/config"})

    assert path == Path("/custom/config/telethon-cli/config.json")


def test_user_config_path_falls_back_to_home():
    path = user_config_path({"HOME": "/home/demo"})

    assert path == Path("/home/demo/.config/telethon-cli/config.json")


def test_load_user_config_returns_empty_dict_when_file_is_missing(tmp_path):
    assert load_user_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")}) == {}


def test_load_user_config_reads_valid_values(tmp_path):
    _write_user_config(tmp_path, {"api_id": 100, "api_hash": "hash"})

    values = load_user_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})

    assert values == {"api_id": 100, "api_hash": "hash"}


def test_load_user_config_rejects_invalid_json(tmp_path):
    config_dir = tmp_path / "xdg" / "telethon-cli"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text("not json", encoding="utf-8")

    with pytest.raises(CLIError, match="Invalid user config"):
        load_user_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})


def test_load_user_config_rejects_non_object_payload(tmp_path):
    config_dir = tmp_path / "xdg" / "telethon-cli"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text("[]", encoding="utf-8")

    with pytest.raises(CLIError, match="must contain a JSON object"):
        load_user_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})


def test_load_user_config_rejects_unknown_keys(tmp_path):
    _write_user_config(tmp_path, {"api_key": "x"})

    with pytest.raises(CLIError, match="Unknown key 'api_key'"):
        load_user_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})


def test_load_user_config_rejects_non_scalar_values(tmp_path):
    _write_user_config(tmp_path, {"proxy": ["socks5://host:1080"]})

    with pytest.raises(CLIError, match="must be a string or an integer"):
        load_user_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})


def test_load_user_config_rejects_boolean_values(tmp_path):
    _write_user_config(tmp_path, {"api_id": True})

    with pytest.raises(CLIError, match="must be a string or an integer"):
        load_user_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
