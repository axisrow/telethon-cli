"""Flag values are read as the parameter's annotation says (issue #18).

Through the real parser, on a client that writes down what telethon would be
asked for. Without network.
"""
import pytest

from telethon_cli import app, runtime


class _RecordingClient:
    """A connected, authorized client that records the method it is asked for."""

    calls = []

    def __init__(self, session, api_id, api_hash, **kwargs):
        pass

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return True

    def __getattr__(self, name):
        async def _method(*args, **kwargs):
            _RecordingClient.calls.append((name, args, kwargs))
            return {"method": name}

        return _method


def _run_command(monkeypatch, capsys, *arguments):
    """Runs one CLI command on the recording client: (exit code, last call, stderr)."""
    monkeypatch.setattr(runtime, "TelegramClient", _RecordingClient)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    _RecordingClient.calls = []
    code = app.main([*arguments, "--api-id", "100", "--api-hash", "hash", "--output", "json"])
    captured = capsys.readouterr()
    return code, (_RecordingClient.calls[-1] if _RecordingClient.calls else None), captured.err


def test_a_text_parameter_keeps_its_text(monkeypatch, capsys, project_root):
    code, call, _stderr = _run_command(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "12345")

    assert code == 0
    assert call[2]["message"] == "12345" and type(call[2]["message"]) is str

    _code, call, _stderr = _run_command(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "null")

    assert call[2]["message"] == "null"


def test_numbers_and_booleans_are_read_as_such(monkeypatch, capsys, project_root):
    code, call, stderr = _run_command(
        monkeypatch, capsys, "messages", "iter-messages", "--entity", "me", "--limit", "10")

    assert (code, stderr) == (0, "")
    assert call[2]["limit"] == 10 and type(call[2]["limit"]) is int

    _code, call, _stderr = _run_command(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--message", "x", "--link-preview", "false")

    assert call[2]["link_preview"] is False


def test_a_value_the_annotation_does_not_allow_exits_2_before_any_client(monkeypatch, capsys, project_root):
    code, call, stderr = _run_command(
        monkeypatch, capsys, "messages", "iter-messages", "--entity", "me", "--limit", "abc")

    assert code == 2
    assert call is None
    assert "--limit must be a number, not 'abc'" in stderr


def test_a_ref_in_a_flag_without_developer_mode_exits_2(monkeypatch, capsys, project_root):
    code, _call, stderr = _run_command(
        monkeypatch, capsys, "users", "get-entity", "--entity", '{"$ref": "telethon.TelegramClient"}')

    assert code == 2
    assert "developer mode" in stderr
