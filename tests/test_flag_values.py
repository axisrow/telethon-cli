"""Flag values are read as the parameter's annotation says (issue #18).

Through the real parser, on a client that writes down what telethon would be
asked for. Without network.
"""
import datetime

import pytest
from telethon.tl import types
from telethon.tl.functions.messages import SearchRequest, SendMessageRequest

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
    # A count is whole: telethon annotates `limit` as float only for `null`.
    assert "--limit must be an integer, not 'abc'" in stderr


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


# --- JSON-like text reaches the request as text (issue #31) -------------------

_DATE = datetime.datetime(2026, 1, 1)
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")


def _sent():
    return types.Updates(updates=[], users=[], chats=[], date=_DATE, seq=0)


def _run_on_transport(monkeypatch, capsys, *arguments):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([*arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


def test_a_json_object_message_is_sent_as_text(monkeypatch, transport, capsys, project_root):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]

    code, captured = _run_on_transport(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--message", '{"a":"b","z":0}')

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMessageRequest)
    assert request.message == '{"a":"b","z":0}'
    assert request.entities == []


def test_a_json_list_message_is_sent_as_text(monkeypatch, transport, capsys, project_root):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]

    code, captured = _run_on_transport(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--message", "[123]")

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMessageRequest)
    assert request.message == "[123]"


def test_a_json_like_search_stays_text(monkeypatch, transport, capsys, project_root):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [
        types.messages.MessagesSlice(count=1, messages=[], chats=[], users=[], topics=[])]

    code, captured = _run_on_transport(
        monkeypatch, capsys,
        "messages", "iter-messages", "--entity", "me", "--search", '{"a":1}', "--limit", "1")

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SearchRequest)
    assert request.q == '{"a":1}'


def test_a_numeric_path_reaches_telethon_as_a_path(monkeypatch, transport, capsys, project_root):
    """`uploads send-file --file 12345` gives telethon the string path, so its
    own refusal is the file-shaped one and nothing is sent."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]

    with pytest.raises(ValueError, match="Failed to convert 12345"):
        _run_on_transport(
            monkeypatch, capsys,
            "uploads", "send-file", "--entity", "me", "--file", "12345")

    assert transport.requests == []


def test_a_null_file_is_a_path_not_the_text_branch(monkeypatch, transport, capsys, project_root):
    """`--file null` used to send a plain text message; now it is the path
    "null" and telethon refuses it as a file before anything is sent."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]

    with pytest.raises(ValueError, match="Failed to convert null"):
        _run_on_transport(
            monkeypatch, capsys,
            "messages", "send-message", "--entity", "me", "--message", "hi", "--file", "null")

    assert transport.requests == []
