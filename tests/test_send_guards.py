"""Flags telethon accepts but silently leaves out of the request (issue #29).

Two layers, both offline. The audit's methodology itself — the real
``send_message``/``send_file`` on a scripted sender, the file built as an
``InputMediaDice`` so nothing is uploaded — makes every row of
``runtime._DROPPED_FLAGS`` true on the installed telethon, and turns red on a
telethon that starts forwarding the fields. The CLI layer: the command refuses
before a client exists, naming the flags it would have dropped.
"""
import asyncio
import datetime
import json

from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.tl import types
from telethon.tl.functions.messages import (
    SendMediaRequest,
    SendMessageRequest,
    SendMultiMediaRequest,
)

from conftest import _FakeTransport
from telethon_cli import app, runtime


DATE = datetime.datetime(2026, 1, 1)
DICE = {"$call": {"path": "telethon.tl.types.InputMediaDice", "kwargs": {"emoticon": "🎲"}}}
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")


def _sent():
    """An Updates answer that maps to no message: enough for one dispatch."""
    return types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)


def _dice():
    return types.InputMediaDice(emoticon="🎲")


async def _self_peer(_entity):
    return types.InputPeerSelf()


def _offline_client(sender):
    """A real TelegramClient on the scripted sender: telethon's own method
    bodies run, the TLRequest is intercepted at the client boundary, and
    nothing reaches the network."""
    client = TelegramClient(MemorySession(), 100, "hash")
    client._sender = sender
    client.get_input_entity = _self_peer
    return client


def _run(monkeypatch, capsys, *arguments):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([*arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


# --- what telethon 1.46.0 itself does with the flags -------------------------


def test_send_message_with_a_file_leaves_the_flags_out_of_send_media_request():
    transport = _FakeTransport()
    transport.answers = [_sent()]

    async def send():
        return await _offline_client(transport).send_message(
            "me", "caption", file=_dice(),
            noforwards=True, update_stickersets_order=True, invert_media=True,
            allow_paid_floodskip=True, schedule_repeat_period=60,
            quick_reply_shortcut=types.InputQuickReplyShortcut(shortcut="qa"),
            allow_paid_stars=5, link_preview=False)

    asyncio.run(send())

    (request,) = transport.requests
    assert isinstance(request, SendMediaRequest)
    assert (request.noforwards, request.update_stickersets_order,
            request.invert_media, request.allow_paid_floodskip,
            request.schedule_repeat_period, request.quick_reply_shortcut,
            request.allow_paid_stars) == (None,) * 7


def test_send_message_without_a_file_leaves_quick_reply_shortcut_and_invert_media_out():
    transport = _FakeTransport()
    transport.answers = [_sent()]

    async def send():
        return await _offline_client(transport).send_message(
            "me", "x", invert_media=True,
            quick_reply_shortcut=types.InputQuickReplyShortcut(shortcut="qa"))

    asyncio.run(send())

    (request,) = transport.requests
    assert isinstance(request, SendMessageRequest)
    assert (request.quick_reply_shortcut, request.invert_media) == (None, None)


def test_send_message_text_branch_still_forwards_noforwards():
    transport = _FakeTransport()
    transport.answers = [_sent()]

    async def send():
        return await _offline_client(transport).send_message("me", "x", noforwards=True)

    asyncio.run(send())

    (request,) = transport.requests
    assert isinstance(request, SendMessageRequest)
    assert request.noforwards is True


def test_send_file_album_leaves_the_single_file_options_out_of_the_request():
    transport = _FakeTransport()
    transport.answers = [_sent()]

    async def send():
        return await _offline_client(transport).send_file(
            "me", [_dice(), _dice()], caption=["a", "b"], buttons="OK", ttl=60)

    asyncio.run(send())

    (request,) = transport.requests
    # One album dispatch, and the markup the single-file branch would have
    # built has no field to reach: the album request carries none at all.
    assert isinstance(request, SendMultiMediaRequest)
    assert not hasattr(request, "reply_markup")


# --- the CLI refuses before a client exists ----------------------------------


def test_the_cli_refuses_file_flags_telethon_drops(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    payload = json.dumps({"file": DICE, "noforwards": True, "invert_media": True})

    code, captured = _run(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--kwargs-json", payload)

    assert code == 2
    assert transport.requests == []
    assert transport.created == []
    assert "--noforwards" in captured.err
    assert "--invert-media" in captured.err


def test_the_cli_refuses_text_flags_telethon_drops(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    shortcut = json.dumps({
        "$call": {"path": "telethon.tl.types.InputQuickReplyShortcut",
                  "kwargs": {"shortcut": "qa"}}})

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me",
        "--message", "x", "--quick-reply-shortcut", shortcut, "--invert-media", "true")

    assert code == 2
    assert transport.requests == []
    assert "--quick-reply-shortcut" in captured.err


def test_the_cli_refuses_album_only_options_for_an_album(monkeypatch, transport, capsys):
    payload = json.dumps({"file": [DICE, DICE]})

    code, captured = _run(
        monkeypatch, capsys, "uploads", "send-file", "--entity", "me",
        "--kwargs-json", payload, "--buttons", '[["OK"]]', "--ttl", "60")

    assert code == 2
    assert transport.requests == []
    assert "--buttons" in captured.err
    assert "--ttl" in captured.err


def test_the_cli_refuses_kwargs_keys_send_file_swallows(monkeypatch, transport, capsys):
    payload = json.dumps({"file": DICE, "noforwards": True})

    code, captured = _run(
        monkeypatch, capsys,
        "uploads", "send-file", "--entity", "me", "--kwargs-json", payload)

    assert code == 2
    assert transport.requests == []
    assert "noforwards" in captured.err
    assert "**kwargs" in captured.err


# --- what still works ---------------------------------------------------------


def test_a_flag_at_its_default_value_is_not_refused(monkeypatch, transport, capsys):
    """The guard refuses a value the branch drops, not the flag's presence."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]
    payload = json.dumps({"file": DICE, "noforwards": False})

    code, captured = _run(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--kwargs-json", payload)

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMediaRequest)
    assert request.noforwards is None


def test_single_file_buttons_still_reach_the_request(monkeypatch, transport, capsys):
    """The album row of the table does not apply to a single file. From
    `--kwargs-json` a button is a TL object brought with `$call`: a bare
    string there is no button, which telethon drops and sends an empty
    keyboard (issue #36)."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]
    button = {"$call": {"path": "telethon.tl.types.KeyboardButton", "kwargs": {
        "text": "OK", "type": {"$call": {"path": "telethon.tl.types.ButtonTypeDefault"}}}}}
    payload = json.dumps({"file": DICE, "buttons": [[button]]})

    code, captured = _run(
        monkeypatch, capsys,
        "uploads", "send-file", "--entity", "me", "--kwargs-json", payload)

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMediaRequest)
    assert [button.text for row in request.reply_markup.rows for button in row.buttons] == ["OK"]
    bytes(request)


def test_text_branch_still_sends_noforwards(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys,
        "messages", "send-message", "--entity", "me", "--message", "x",
        "--noforwards", "true")

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMessageRequest)
    assert request.noforwards is True
