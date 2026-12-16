"""The pure builder and the four `--buttons` flags (issue #36).

Through the real CLI. `buttons build-reply-markup` is telethon's static
method: it runs with no credentials, no session and no client. A keyboard is
read by telethon's own ``build_reply_markup``, so what telethon would refuse
after connecting, or drop without a word and send as an empty keyboard, is
refused before a client exists.
"""
import contextlib
import datetime
import io
import json

import pytest
from telethon import TelegramClient
from telethon.tl import types
from telethon.tl.functions.messages import EditMessageRequest, SendMediaRequest, SendMessageRequest

from telethon_cli import app, runtime

DATE = datetime.datetime(2026, 1, 1)
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
DICE = json.dumps({"$call": {"path": "telethon.tl.types.InputMediaDice", "kwargs": {"emoticon": "x"}}})
NORMAL = '[["OK", "Cancel"]]'
INLINE = '[{"type": "url", "text": "Site", "url": "https://example.org"}]'
MIXED = '[["OK"], [{"type": "url", "text": "Site", "url": "https://example.org"}]]'
BUILDER = ("buttons", "build-reply-markup")
SENDS = (
    ("messages", "send-message", ("--entity", "me", "--message", "x"), SendMessageRequest),
    ("messages", "edit-message", ("--entity", "me", "--message", "5", "--text", "x"), EditMessageRequest),
    ("uploads", "send-file", ("--entity", "me", "--file", DICE), SendMediaRequest),
)
KEYBOARDS = (
    (NORMAL, "ReplyKeyboardMarkup"),
    (INLINE, "ReplyInlineMarkup"),
    ('{"type": "clear"}', "ReplyKeyboardHide"),
    ('{"type": "force_reply", "placeholder": "Reply"}', "ReplyKeyboardForceReply"),
    ('{"$call": {"path": "telethon.tl.types.ReplyKeyboardHide"}}', "ReplyKeyboardHide"),
    ("null", None),
)


def _sent():
    return types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)


def _run(monkeypatch, capsys, *arguments, client=True):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([*arguments, *(CLIENT_FLAGS if client else ()), "--output", "json"])
    return code, capsys.readouterr()


def _output(captured):
    return json.loads(captured.out)


def _help(*command):
    with contextlib.redirect_stdout(io.StringIO()) as captured, pytest.raises(SystemExit):
        app.build_parser().parse_args([*command, "--help"])
    return " ".join(captured.getvalue().split())


# --- what telethon 1.46.0 itself does with a keyboard -------------------------


def test_telethon_refuses_a_mixed_keyboard_and_drops_what_it_does_not_know():
    markup = TelegramClient.build_reply_markup  # the real, static method

    with pytest.raises(ValueError, match="cannot mix inline with normal buttons"):
        markup([[_text("OK")], [_url()]])

    # Raw strings and classes are no buttons: an empty keyboard is built, and sent.
    for rows in ([["OK"]], [{}], [[]]):
        built = markup(rows)
        assert type(built).__name__ == "ReplyKeyboardMarkup" and built.rows == []


def _text(text):
    from telethon.tl.custom.button import Button

    return Button.text(text)


def _url():
    from telethon.tl.custom.button import Button

    return Button.url("Site", "https://example.org")


# --- the pure builder: no credentials, no session, no client ------------------


def test_the_pure_builder_needs_no_credentials_session_or_client(
        monkeypatch, transport, capsys, project_root):
    for name in ("TG_API_ID", "TG_API_HASH", "TELETHON_API_ID", "TELETHON_API_HASH"):
        monkeypatch.delenv(name, raising=False)

    code, captured = _run(monkeypatch, capsys, *BUILDER, "--buttons", NORMAL, client=False)

    assert (code, captured.err) == (0, "")
    assert transport.created == []
    assert not (project_root / ".telethon-cli").exists()
    assert _output(captured)["_"] == "ReplyKeyboardMarkup"


def test_the_builder_takes_none_and_a_whole_keyboard(monkeypatch, transport, capsys, project_root):
    code, captured = _run(monkeypatch, capsys, *BUILDER, "--buttons", "null", client=False)
    assert (code, _output(captured)) == (0, None)

    for text, name in KEYBOARDS[2:5]:
        code, captured = _run(monkeypatch, capsys, *BUILDER, "--buttons", text, client=False)

        assert (code, _output(captured)["_"]) == (0, name), text

    assert transport.created == []


def test_two_homogeneous_keyboards_are_built(monkeypatch, transport, capsys, project_root):
    code, captured = _run(monkeypatch, capsys, *BUILDER, "--buttons", NORMAL, client=False)

    assert code == 0
    markup = _output(captured)
    assert [button["text"] for row in markup["rows"] for button in row["buttons"]] == ["OK", "Cancel"]

    code, captured = _run(monkeypatch, capsys, *BUILDER, "--buttons", INLINE, client=False)

    assert code == 0
    markup = _output(captured)
    (button,) = [button for row in markup["rows"] for button in row["buttons"]]
    assert (markup["_"], button["text"], button["type"]["url"]) == (
        "ReplyInlineMarkup", "Site", "https://example.org")


@pytest.mark.parametrize(
    "text, message",
    [
        ("[{}]", "--buttons: each button is a string"),
        ("[[]]", "--buttons must hold at least one button"),
        ("[]", "--buttons must hold at least one button"),
        ("{}", "--buttons must be JSON rows of buttons"),
        (MIXED, "--buttons: You cannot mix inline with normal buttons"),
        ('[{"$ref": "telethon.tl.types.KeyboardButton"}]', "is not a button"),
        ('{"type": "clear", "nonsense": 1}', "the 'clear' button takes other arguments"),
    ],
)
def test_what_telethon_would_drop_or_refuse_is_refused_without_a_traceback(
        monkeypatch, transport, capsys, project_root, text, message):
    code, captured = _run(monkeypatch, capsys, *BUILDER, "--buttons", text, client=False)

    assert (code, transport.created) == (2, [])
    assert message in captured.err and "Traceback" not in captured.err


def test_the_builder_refuses_a_bare_call_a_doubled_flag_and_a_list_of_lists(
        monkeypatch, transport, capsys, project_root):
    code, captured = _run(monkeypatch, capsys, *BUILDER, client=False)
    assert (code, "missing a required argument" in captured.err) == (2, True)

    code, captured = _run(
        monkeypatch, capsys, *BUILDER, "--buttons", NORMAL, "--args-json", "[[{}]]", client=False)
    assert (code, "multiple values for argument" in captured.err) == (2, True)

    # A list too deep is no keyboard: telethon would send an empty one.
    code, captured = _run(monkeypatch, capsys, *BUILDER, "--args-json", '[[[{"text": "OK"}]]]', client=False)
    assert (code, transport.created) == (2, [])

    assert transport.created == []


def test_help_says_what_the_flag_takes():
    help_text = _help(*BUILDER)

    assert "JSON rows of buttons" in help_text and "clear" in help_text and "force_reply" in help_text


# --- the send commands: checked before a client exists ------------------------


@pytest.mark.parametrize("group, name, before, _request", SENDS, ids=[send[1] for send in SENDS])
def test_a_broken_keyboard_is_refused_before_the_client(
        monkeypatch, transport, capsys, group, name, before, _request):
    for text in (MIXED, "[{}]", "[[]]"):
        code, captured = _run(monkeypatch, capsys, group, name, *before, "--buttons", text)

        assert (code, transport.created, transport.requests) == (2, [], []), (name, text)
        assert "--buttons" in captured.err


def test_a_string_in_the_json_arguments_is_no_button(monkeypatch, transport, capsys):
    """Telethon would drop it and send an empty keyboard."""
    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "x",
        "--kwargs-json", '{"buttons": [["OK"]]}')

    assert (code, transport.created) == (2, [])
    assert "'OK' is not a button" in captured.err


@pytest.mark.parametrize("group, name, before, request_type", SENDS, ids=[send[1] for send in SENDS])
@pytest.mark.parametrize("text, markup", KEYBOARDS, ids=[keyboard[1] for keyboard in KEYBOARDS])
def test_a_keyboard_reaches_the_request_whole(
        monkeypatch, transport, capsys, group, name, before, request_type, text, markup):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]

    code, captured = _run(monkeypatch, capsys, group, name, *before, "--buttons", text)

    assert (code, captured.err) == (0, ""), (name, text)
    (request,) = transport.requests
    assert isinstance(request, request_type)
    assert type(request.reply_markup).__name__ == (markup or "NoneType"), text
    bytes(request)
