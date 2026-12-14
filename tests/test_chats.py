import datetime
import json

import pytest
from telethon import errors
from telethon.tl import types

from telethon_cli import app
from telethon_cli.runtime import CHAT_WRITE_OPERATIONS, DEFAULT_RPC_OPERATIONS


GROUP_ID = 4321
GROUP = -GROUP_ID  # the marked id of a basic group
CHANNEL_ID = 1234
CHANNEL = -(10**12 + CHANNEL_ID)  # the marked id of a supergroup or a channel
MEMBER_ID = 9000000001
MEMBER = types.InputPeerUser(MEMBER_ID, 555)  # what the session answers for the member
CLIENT_FLAGS = ("--api-id", "12345", "--api-hash", "0123456789abcdef0123456789abcdef")
DATE = datetime.datetime(2026, 1, 1)
LINK = "https://t.me/+qa-link"

# The peer the session answers for each chat type.
CHANNEL_PEER = types.InputPeerChannel(CHANNEL_ID, 777)
GROUP_PEER = types.InputPeerChat(GROUP_ID)
CHAT_TYPES = pytest.mark.parametrize(
    "chat, peer",
    [(CHANNEL, CHANNEL_PEER), (GROUP, GROUP_PEER)],
    ids=["channel-or-supergroup", "basic-group"],
)
WRITES = pytest.mark.parametrize(
    "name, flags",
    [("add-member", ("--user", "qa_bot")), ("export-invite", ())],
    ids=["add-member", "export-invite"],
)


def _argv(name, flags, entity, *more):
    return ["chats", name, "--entity", str(entity), *flags, *more, *CLIENT_FLAGS, "--output", "json"]


def _invited():
    """What Telegram answers a member was added with. The constructor of that
    answer differs between TL layers; the write itself does not."""
    return types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)


def _link(**fields):
    """What Telegram answers an exported invite link with."""
    return types.ChatInviteExported(link=LINK, admin_id=42, date=DATE, **fields)


@pytest.fixture(autouse=True)
def selected_account(monkeypatch):
    """Every write runs on the explicitly selected account `qa`."""
    monkeypatch.setenv("TG_SESSION", "qa")


@pytest.mark.parametrize(
    "chat, peer, request_name, encoded, fields",
    [
        (
            CHANNEL,
            CHANNEL_PEER,
            "InviteToChannelRequest",
            52,
            {"channel": types.InputChannel(CHANNEL_ID, 777), "users": [types.InputUser(MEMBER_ID, 555)]},
        ),
        (
            GROUP,
            GROUP_PEER,
            "AddChatUserRequest",
            36,
            {"chat_id": GROUP_ID, "user_id": types.InputUser(MEMBER_ID, 555), "fwd_limit": 0},
        ),
    ],
    ids=["channel-or-supergroup", "basic-group"],
)
def test_add_member_sends_the_request_of_the_chat_type(transport, capsys, chat, peer, request_name, encoded, fields):
    transport.input_peers = {chat: peer, "qa_bot": MEMBER}
    transport.answers = [_invited()]

    code = app.main(_argv("add-member", ("--user", "qa_bot"), chat))
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    # telethon's own resolve of the request then asks for the input objects again.
    assert transport.input_entities[:2] == [chat, "qa_bot"]
    assert transport.created == [
        ("qa", {"request_retries": 0, "flood_sleep_threshold": 0, "auto_reconnect": False})
    ]
    (request,) = transport.requests
    assert type(request).__name__ == request_name
    # The encoded bytes prove that what the flags let through serializes
    # (telethon encodes inside its sender, which the fake stands in for).
    assert len(bytes(request)) == encoded
    assert {name: getattr(request, name) for name in fields} == fields
    assert json.loads(captured.out) == {"_": "Updates", "updates": [], "users": [], "chats": [], "date": "2026-01-01 00:00:00", "seq": 0}


@WRITES
@CHAT_TYPES
def test_write_without_the_right_is_rejected_and_not_retried(transport, capsys, name, flags, chat, peer):
    transport.input_peers = {chat: peer, "qa_bot": MEMBER}
    transport.answers = [lambda request: errors.ChatAdminRequiredError(request)]

    code = app.main(_argv(name, flags, chat))
    captured = capsys.readouterr()

    assert code == 2
    assert "Telegram rejected `chats {}`".format(name) in captured.err
    assert "ChatAdminRequiredError" in captured.err
    assert captured.out == ""
    assert len(transport.requests) == 1


@WRITES
@pytest.mark.parametrize(
    "target, peer",
    [("me", types.InputPeerSelf()), (MEMBER_ID, MEMBER)],
    ids=["saved-messages", "user"],
)
def test_target_that_is_not_a_group_or_a_channel_sends_nothing(transport, capsys, name, flags, target, peer):
    transport.input_peers = {target: peer, "qa_bot": MEMBER}

    code = app.main(_argv(name, flags, target))
    captured = capsys.readouterr()

    assert code == 2
    assert "{!r} is not a group or a channel: nothing was sent".format(target) in captured.err
    assert captured.out == ""
    assert transport.requests == []


def test_member_that_is_not_a_user_is_refused_not_uncertain(transport, capsys):
    transport.input_peers = {CHANNEL: CHANNEL_PEER, "qa_bot": GROUP_PEER}

    code = app.main(_argv("add-member", ("--user", "qa_bot"), CHANNEL))
    captured = capsys.readouterr()

    # Exit 2, not the 3 of a write Telegram did not confirm: nothing left.
    assert code == 2
    assert "'qa_bot' is not a user: nothing was sent" in captured.err
    assert "Uncertain" not in captured.err
    assert captured.out == ""
    assert transport.requests == []


@CHAT_TYPES
def test_export_invite_sends_one_request_with_the_flags(transport, capsys, chat, peer):
    transport.input_peers = {chat: peer}
    transport.answers = [_link(title="QA", expire_date=1800000000, usage_limit=5, usage=0)]

    code = app.main(
        _argv("export-invite", (), chat, "--title", "QA", "--expire-date", "1800000000", "--usage-limit", "5")
    )
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    (request,) = transport.requests
    assert type(request).__name__ == "ExportChatInviteRequest"
    assert (request.peer, request.title, request.expire_date, request.usage_limit) == (peer, "QA", 1800000000, 5)
    # The encoded length, per chat type: proof that what the flags let
    # through serializes (telethon encodes inside its sender, which the
    # fake stands in for).
    assert len(bytes(request)) == (40 if peer is CHANNEL_PEER else 32)
    assert request.request_needed is None
    exported = json.loads(captured.out)
    assert (exported["_"], exported["link"], exported["usage_limit"]) == ("ChatInviteExported", LINK, 5)


def test_export_invite_without_limits_exports_a_link_that_never_expires(transport, capsys):
    transport.input_peers = {CHANNEL: CHANNEL_PEER}
    transport.answers = [_link(permanent=True)]

    code = app.main(_argv("export-invite", (), CHANNEL))
    captured = capsys.readouterr()

    assert code == 0
    (request,) = transport.requests
    assert (request.title, request.expire_date, request.usage_limit) == (None, None, None)
    assert len(bytes(request)) == 28
    assert json.loads(captured.out)["permanent"] is True


@pytest.mark.parametrize(
    "payload, message",
    [
        ('{"title": 5}', "--title must be text, not 5"),
        ('{"expire_date": true}', "--expire-date must be a 32-bit integer, not True"),
        ('{"usage_limit": "abc"}', "--usage-limit must be a 32-bit integer, not 'abc'"),
        ('{"usage_limit": 99999999999}', "--usage-limit must be a 32-bit integer, not 99999999999"),
    ],
)
def test_flag_telegram_cannot_take_is_refused_without_a_client(transport, capsys, payload, message):
    code = app.main(_argv("export-invite", (), CHANNEL, "--kwargs-json", payload))

    assert code == 2
    captured = capsys.readouterr()
    assert captured.err == message + "\n"
    assert captured.out == ""
    assert transport.created == []


def test_title_is_taken_as_text_not_json(transport, capsys):
    transport.input_peers = {CHANNEL: CHANNEL_PEER}
    transport.answers = [_link(title="null")]

    code = app.main(_argv("export-invite", (), CHANNEL, "--title", "null"))
    captured = capsys.readouterr()

    assert code == 0
    (request,) = transport.requests
    assert request.title == "null"
    assert json.loads(captured.out)["title"] == "null"


@WRITES
def test_missing_flag_is_an_error_without_a_client(transport, capsys, name, flags):
    code = app.main(["chats", name, *CLIENT_FLAGS, "--output", "json"])

    assert code == 2
    captured = capsys.readouterr()
    assert "Invalid arguments for telethon_cli.chats.{}: missing a required argument: 'entity'".format(
        name.replace("-", "_")
    ) in captured.err
    assert captured.out == ""
    assert transport.created == []


@WRITES
def test_writes_need_an_explicitly_selected_account(transport, capsys, monkeypatch, name, flags):
    monkeypatch.delenv("TG_SESSION", raising=False)

    code = app.main(_argv(name, flags, CHANNEL))
    captured = capsys.readouterr()

    assert code == 2
    assert "`chats {}` changes Telegram and needs an explicitly selected account".format(name) in captured.err
    assert captured.out == ""
    assert transport.created == []
    assert transport.requests == []


def test_gate_rows_do_not_shadow_the_operations_floodgate_prices():
    """A row in `CHAT_WRITE_OPERATIONS` is dropped once a Floodgate release
    prices the request itself: a row that shadows Floodgate's own would
    silently override it. This fails on the release that registers one."""
    assert not CHAT_WRITE_OPERATIONS.keys() & DEFAULT_RPC_OPERATIONS.keys()
