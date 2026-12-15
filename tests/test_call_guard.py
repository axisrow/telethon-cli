"""No client exists outside create_client (issue #12). Without network."""
import argparse

import pytest
from telethon import TelegramClient, utils
from telethon.tl import types

from telethon_cli import app, runtime, serialization
from telethon_cli.errors import CLIError


def test_call_method_cannot_create_a_client(monkeypatch, tmp_path):
    created = []

    class _Client:
        def __init__(self, *args, **kwargs):
            created.append((args, kwargs))

    monkeypatch.setattr(runtime, "TelegramClient", _Client)

    with pytest.raises(CLIError, match="create_client"):
        runtime.run_project_call(
            argparse.Namespace(api_id=100, api_hash="hash", session=None, password=None, env_file=None),
            _Client,
            method_name="start",
            init_args=[str(tmp_path / "session"), 1, "hash"],
        )

    # Refused before the class was called.
    assert created == []


def test_refuse_client_covers_the_real_class_and_its_subclasses():
    class _Derived(TelegramClient):
        pass

    for target in (TelegramClient, _Derived):
        with pytest.raises(CLIError, match="Floodgate"):
            runtime.refuse_client(target, "`call --method`")


def test_call_method_still_runs_for_other_classes():
    class _Widget:
        def __init__(self, size):
            self.size = size

        def doubled(self):
            return self.size * 2

    result = runtime.run_project_call(
        argparse.Namespace(api_id=100, api_hash="hash", session=None, password=None, env_file=None),
        _Widget,
        method_name="doubled",
        init_args=[21],
    )

    assert result == 42


def test_dollar_call_cannot_create_a_client(monkeypatch, tmp_path):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    with pytest.raises(CLIError, match="create_client"):
        serialization.materialize_payload({"$call": {
            "path": "telethon.TelegramClient",
            "args": [str(tmp_path / "session"), 1, "hash"],
        }})

    # Refused before the class was called: a client would have made a session file.
    assert list(tmp_path.iterdir()) == []


def test_dollar_call_still_runs_for_other_callables(monkeypatch):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    peer = {"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}}
    result = serialization.materialize_payload(
        {"$call": {"path": "telethon.utils.get_peer_id", "args": [peer, False]}})

    assert result == utils.get_peer_id(types.PeerUser(7), add_mark=False)


def test_dollar_ref_without_developer_mode_exits_2_without_a_traceback(project_root, capsys):
    code = app.main([
        "users", "get-entity",
        "--entity", '{"$ref": "telethon.TelegramClient"}',
        "--api-id", "1", "--api-hash", "x",
    ])

    assert code == 2
    assert "developer mode" in capsys.readouterr().err


def test_dollar_call_of_the_client_class_in_a_flag_exits_2_without_a_traceback(
        project_root, capsys, monkeypatch):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    code = app.main([
        "users", "get-entity",
        "--entity", '{"$call": {"path": "telethon.TelegramClient", "args": ["s", 1, "h"]}}',
        "--api-id", "1", "--api-hash", "x",
    ])

    assert code == 2
    assert "create_client" in capsys.readouterr().err
