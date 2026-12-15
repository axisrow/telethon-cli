"""Flag values are read as the parameter's annotation says (issue #18).

Through the real parser, on a client that writes down what telethon would be
asked for. Without network.
"""
import pytest
from telethon.tl import types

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


# --- objects in flags, without developer mode (issue #17) -------------------


def test_objects_are_built_for_telethon_without_developer_mode(monkeypatch, capsys, project_root):
    code, call, _stderr = _run_command(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--message", "x", "--buttons", '[["OK"]]')
    assert (code, type(call[2]["buttons"][0][0]).__name__) == (0, "Button")

    code, call, _stderr = _run_command(
        monkeypatch, capsys, "chats", "iter-participants", "--entity", "me",
        "--filter", "ChannelParticipantsAdmins")
    assert (code, call[2]["filter"]) == (0, types.ChannelParticipantsAdmins)

    code, call, _stderr = _run_command(
        monkeypatch, capsys, "uploads", "upload-file", "--file", "/tmp/x", "--key", "00ff")
    assert (code, call[2]["key"]) == (0, b"\x00\xff")


def test_an_object_flag_that_does_not_fit_exits_2(monkeypatch, capsys, project_root):
    code, call, stderr = _run_command(
        monkeypatch, capsys, "chats", "iter-participants", "--entity", "me", "--filter", "Nope")

    assert (code, call) == (2, None)
    assert "--filter must be a filter class" in stderr

    code, _call, stderr = _run_command(
        monkeypatch, capsys, "updates", "add-event-handler", "--callback", "handle")

    assert (code, "which a flag cannot carry" in stderr) == (2, True)


def test_help_says_what_each_flag_carries(capsys):
    with pytest.raises(SystemExit):
        app.build_parser().parse_args(["messages", "send-message", "--help"])
    help_text = capsys.readouterr().out

    assert "--link-preview LINK_PREVIEW" in help_text and "true or false" in help_text
    assert "--message MESSAGE" in help_text and "text" in help_text
    assert "--buttons BUTTONS" in help_text and "JSON rows of buttons" in help_text
