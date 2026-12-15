import pytest
from telethon import utils
from telethon.tl import types

from telethon_cli import serialization
from telethon_cli.errors import CLIError
from telethon_cli.serialization import materialize_payload, parse_json_input


def test_parse_json_input_wraps_file_read_errors(tmp_path):
    missing_file = tmp_path / "missing.json"

    with pytest.raises(CLIError, match="Unable to read JSON file"):
        parse_json_input(file_path=str(missing_file), default=[])


def test_dollar_call_cannot_create_a_client(monkeypatch, tmp_path):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    with pytest.raises(CLIError, match="create_client"):
        materialize_payload({"$call": {
            "path": "telethon.TelegramClient",
            "args": [str(tmp_path / "session"), 1, "hash"],
        }})

    # Refused before the class was called: a client would have made a session file.
    assert list(tmp_path.iterdir()) == []


def test_dollar_call_still_runs_for_other_callables(monkeypatch):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    peer = {"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}}
    result = materialize_payload(
        {"$call": {"path": "telethon.utils.get_peer_id", "args": [peer, False]}})

    assert result == utils.get_peer_id(types.PeerUser(7), add_mark=False)
