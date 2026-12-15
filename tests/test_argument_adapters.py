"""Three methods telethon 1.46.0 cannot take the way the flag reads it
(issues #41, #42 and #43).

Two layers, both offline: what telethon itself does on the real method over a
scripted sender, and what the CLI does about it — the arguments are adapted
or refused before any client exists, or, where only the resolved peer tells
the case, before the request that would change Telegram.
"""
import argparse
import asyncio
import contextlib
import datetime
import io
import json

import pytest
from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.tl import types
from telethon.tl.functions.channels import EditAdminRequest
from telethon.tl.functions.messages import (
    EditChatAdminRequest,
    ReadHistoryRequest,
    SendMessageRequest,
)

from conftest import _FakeTransport
from telethon_cli import app, registry, runtime

DATE = datetime.datetime(2026, 1, 1)
UTC = datetime.timezone.utc
OFFSET = 1797220000  # 2026-12-16, Unix seconds
OLDER = datetime.datetime(2025, 6, 1)  # the dialog's last message, before OFFSET
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
READ = ("messages", "send-read-acknowledge", "--entity", "me")
EDIT_ADMIN = ("chats", "edit-admin", "--entity", "group", "--user", "peer")
GROUP = {"group": types.InputPeerChat(1), "peer": types.InputUser(2, 3)}
SUPERGROUP = {"group": types.InputPeerChannel(4, 5), "peer": types.InputUser(2, 3)}
MESSAGE = '{"$call": {"path": "telethon.tl.types.InputMessageID", "kwargs": {"id": %d}}}'


def _sent():
    return types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)


def _affected():
    return types.messages.AffectedMessages(pts=1, pts_count=1)


def _dialogs_slice():
    """One dialog whose last message is OLDER: a page that is not empty."""
    return types.messages.DialogsSlice(
        count=1,
        dialogs=[types.Dialog(
            peer=types.PeerUser(1), top_message=5, read_inbox_max_id=0, read_outbox_max_id=0,
            unread_count=0, unread_mentions_count=0, unread_reactions_count=0,
            unread_poll_votes_count=0, notify_settings=types.PeerNotifySettings())],
        chats=[], users=[types.User(id=1, access_hash=5)],
        messages=[types.Message(id=5, peer_id=types.PeerUser(1), date=OLDER, message="x")])


def _run(monkeypatch, capsys, *arguments):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([*arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


def _wire(transport):
    """What left the client, read and serialized at send time: telethon reuses
    the request object from one page to the next, so it cannot be read after."""
    wire = []
    send = transport.send

    def recording(request, ordered=False):
        wire.append((type(request).__name__, getattr(request, "offset_date", None), bytes(request)))
        return send(request, ordered=ordered)

    transport.send = recording
    return wire


def _serialized(transport):
    """What left the client can go on the wire."""
    return [bytes(request) for request in transport.requests]


def _help(*command):
    with contextlib.redirect_stdout(io.StringIO()) as captured, pytest.raises(SystemExit):
        app.build_parser().parse_args([*command, "--help"])
    return " ".join(captured.getvalue().split())


def _offline_client(sender):
    """A real TelegramClient on the scripted sender that resolves no peer:
    everything it is asked to resolve is already a TL peer."""
    client = TelegramClient(MemorySession(), 100, "hash")
    client._sender = sender

    async def resolved(peer):
        return peer

    client.get_input_entity = resolved
    return client


# --- dialogs --offset-date: telethon calls .timestamp() on it (issue #41) ----


def test_telethon_calls_timestamp_on_the_offset_date():
    transport = _FakeTransport()
    transport.answers = [_dialogs_slice()]
    client = _offline_client(transport)

    with pytest.raises(AttributeError, match="'int' object has no attribute 'timestamp'"):
        asyncio.run(client.get_dialogs(limit=1, offset_date=OFFSET))

    transport.answers = [_dialogs_slice()]
    dialogs = asyncio.run(client.get_dialogs(
        limit=1, offset_date=datetime.datetime.fromtimestamp(OFFSET, UTC)))

    assert len(dialogs) == 1


@pytest.mark.parametrize("name", ["get-dialogs", "iter-dialogs"])
def test_an_offset_date_as_unix_time_reaches_the_request_as_a_date(
        monkeypatch, transport, capsys, name):
    transport.answers = [_dialogs_slice()]
    wire = _wire(transport)

    code, captured = _run(monkeypatch, capsys, "dialogs", name, "--limit", "1", "--offset-date", str(OFFSET))

    assert (code, captured.err) == (0, "")
    # A page that is not empty: the dialog is kept, its last message is older.
    assert len(json.loads(captured.out)) == 1
    assert [(kind, date) for kind, date, _ in wire] == [
        ("GetDialogsRequest", datetime.datetime.fromtimestamp(OFFSET, UTC))]
    assert wire[0][2]  # serialized as the wire takes it


@pytest.mark.parametrize("name", ["get-dialogs", "iter-dialogs"])
def test_the_offset_date_still_cuts_the_page_where_it_says(monkeypatch, transport, capsys, name):
    transport.answers = [_dialogs_slice()]
    wire = _wire(transport)
    before_the_message = int(datetime.datetime(2025, 1, 1, tzinfo=UTC).timestamp())

    code, captured = _run(
        monkeypatch, capsys, "dialogs", name, "--limit", "1", "--offset-date", str(before_the_message))

    assert code == 0
    assert json.loads(captured.out) == []
    assert wire[0][1] == datetime.datetime(2025, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("text, expected", [("null", None), ("1797220000.75", datetime.datetime.fromtimestamp(OFFSET + 0.75, UTC))])
@pytest.mark.parametrize("name", ["get-dialogs", "iter-dialogs"])
def test_a_null_offset_date_and_a_fraction_of_a_second_are_taken(
        monkeypatch, transport, capsys, name, text, expected):
    transport.answers = [_dialogs_slice()]
    wire = _wire(transport)

    code, captured = _run(monkeypatch, capsys, "dialogs", name, "--limit", "1", "--offset-date", text)

    assert (code, captured.err) == (0, "")
    assert wire[0][1] == expected


def test_an_offset_date_that_is_omitted_is_omitted(monkeypatch, transport, capsys):
    transport.answers = [_dialogs_slice()]
    wire = _wire(transport)

    code, captured = _run(monkeypatch, capsys, "dialogs", "get-dialogs", "--limit", "1")

    assert code == 0
    assert wire[0][1] is None


@pytest.mark.parametrize(
    "name, payload, message",
    [
        ("get-dialogs", ("--limit", "1", "--offset-date", "abc"), "--offset-date must be a number"),
        ("get-dialogs", ("--limit", "1", "--offset-date", "100000000000000"), "must be Unix time in seconds"),
        ("iter-dialogs", ("--limit", "1", "--offset-date", "-100000000000000"), "must be Unix time in seconds"),
        ("get-dialogs", ("--limit", "1", "--kwargs-json", '{"offset_date": "1797220000"}'),
         "must be Unix time in seconds"),
        ("iter-dialogs", ("--limit", "1", "--kwargs-json", '{"offset_date": {}}'),
         "must be Unix time in seconds"),
    ],
)
def test_an_offset_date_that_names_no_date_is_refused_before_the_client(
        monkeypatch, transport, capsys, name, payload, message):
    code, captured = _run(monkeypatch, capsys, "dialogs", name, *payload)

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert message in captured.err


def test_the_other_dates_are_left_as_telethon_documents_them(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "x",
        "--schedule", str(OFFSET))

    assert code == 0
    assert transport.requests[-1].schedule_date == OFFSET

    transport.answers = [types.messages.Messages(messages=[], topics=[], chats=[], users=[])]
    code, captured = _run(
        monkeypatch, capsys, "messages", "iter-messages", "--entity", "me", "--limit", "1",
        "--offset-date", str(OFFSET))

    assert code == 0
    assert transport.requests[-1].offset_date == OFFSET


def test_help_says_seconds_and_utc_where_the_flag_is_a_date():
    assert "--offset-date OFFSET_DATE Unix time in seconds, UTC" in _help("dialogs", "get-dialogs")
    assert "--offset-date OFFSET_DATE a number" in _help("messages", "iter-messages")


# --- send-read-acknowledge --message: telethon reads message.id (issue #42) --


def test_telethon_reads_an_id_off_the_message_object():
    transport = _FakeTransport()
    transport.answers = [_affected()]
    client = _offline_client(transport)

    for message in (10, [3, 10]):
        with pytest.raises(AttributeError, match="'int' object has no attribute 'id'"):
            asyncio.run(client.send_read_acknowledge(types.InputPeerSelf(), message))

    # An empty list is "read everything".
    asyncio.run(client.send_read_acknowledge(types.InputPeerSelf(), []))
    (request,) = transport.requests
    assert isinstance(request, ReadHistoryRequest) and request.max_id == 0


@pytest.mark.parametrize(
    "message, max_id",
    [
        ("10", 10),
        ("[3, 10]", 10),
        (MESSAGE % 7, 7),
        ("[" + (MESSAGE % 7) + ", " + (MESSAGE % 4) + "]", 7),
    ],
    ids=["an id", "a list of ids", "a message object", "a list of message objects"],
)
def test_message_ids_name_what_to_read_up_to(monkeypatch, transport, capsys, message, max_id):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_affected()]

    code, captured = _run(monkeypatch, capsys, *READ, "--message", message)

    assert (code, captured.err) == (0, "")
    assert [request.max_id for request in transport.requests] == [max_id]
    assert isinstance(transport.requests[0], ReadHistoryRequest)
    _serialized(transport)


def _namespace():
    return argparse.Namespace(api_id=100, api_hash="hash", session="qa", password=None, env_file=None)


def test_real_message_objects_are_left_to_telethon(transport):
    """A `types.Message` cannot come from a flag: it is telethon's own to read,
    and the adapter leaves it alone."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_affected()]
    (command,) = [item for item in registry.discover_public_commands() if item.name == "send_read_acknowledge"]
    messages = [types.Message(id=7, peer_id=types.PeerUser(1), date=DATE, message="x"),
                types.Message(id=4, peer_id=types.PeerUser(1), date=DATE, message="y")]

    runtime.run_public_command(_namespace(), command, [], {"entity": "me", "message": messages})

    assert [request.max_id for request in transport.requests] == [7]


def test_an_explicit_max_id_keeps_its_priority_over_the_message(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_affected()]

    code, captured = _run(monkeypatch, capsys, *READ, "--message", "50", "--max-id", "10")

    assert code == 0
    assert [request.max_id for request in transport.requests] == [10]


@pytest.mark.parametrize(
    "extra",
    [
        ("--message", "10", "--max-id", "null"),
        ("--message", "[3, 10]", "--max-id", "null"),
        ("--kwargs-json", '{"message": 10, "max_id": null}'),
        ("--kwargs-json", '{"message": [3, 10], "max_id": null}'),
    ],
    ids=["an id", "a list of ids", "an id in JSON", "a list of ids in JSON"])
def test_a_null_max_id_is_no_maximum_so_the_ids_are_read(monkeypatch, transport, capsys, extra):
    """`--max-id null` is "not set", as for any parameter whose default is
    None. Read as given, it let the ids through to telethon, which fell on
    `message.id` after the client had connected."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_affected()]

    code, captured = _run(monkeypatch, capsys, *READ, *extra)

    assert (code, captured.err) == (0, ""), extra
    assert [request.max_id for request in transport.requests] == [10]
    _serialized(transport)


@pytest.mark.parametrize(
    "extra", [("--entity", "me", "--message", "[3, 10]"), ("--args-json", '["me", [3, 10]]')],
    ids=["by flag", "positional"])
def test_message_ids_name_what_to_read_up_to_however_they_are_given(monkeypatch, transport, capsys, extra):
    """By flag, or as the second positional argument of `--args-json`: the
    call is read as the method is called, `self` left out."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_affected()]

    code, captured = _run(monkeypatch, capsys, "messages", "send-read-acknowledge", *extra)

    assert (code, captured.err) == (0, ""), extra
    assert [request.max_id for request in transport.requests] == [10]
    _serialized(transport)


@pytest.mark.parametrize(
    "message",
    [
        "[]",
        "[3, " + (MESSAGE % 10) + "]",
        "[" + (MESSAGE % 10) + ", 3]",
    ],
    ids=["empty", "id then object", "object then id"],
)
def test_an_empty_or_mixed_list_is_refused_before_the_client(monkeypatch, transport, capsys, message):
    transport.input_peers = {"me": types.InputPeerSelf()}

    code, captured = _run(monkeypatch, capsys, *READ, "--message", message)

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--message takes integer message ids or Message objects" in captured.err
    assert "--max-id" in captured.err


def test_clearing_mentions_and_reactions_reads_up_to_the_ids_too(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_affected(), _affected(), _affected()]

    code, captured = _run(
        monkeypatch, capsys, *READ, "--message", "[3, 10]", "--clear-mentions", "true",
        "--clear-reactions", "true")

    assert code == 0
    assert [type(request).__name__ for request in transport.requests] == [
        "ReadMentionsRequest", "ReadReactionsRequest", "ReadHistoryRequest"]
    assert transport.requests[-1].max_id == 10
    _serialized(transport)


def test_no_message_and_no_max_id_is_telethon_own_read_everything(monkeypatch, transport, capsys):
    """As documented for the method: the CLI adds nothing and refuses nothing there."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_affected()]

    code, captured = _run(monkeypatch, capsys, *READ)

    assert code == 0
    assert [request.max_id for request in transport.requests] == [0]


# --- chats edit-admin in a normal group: only the overall status (issue #43) --


def test_telethon_derives_the_status_of_a_normal_group_and_fails_on_the_way():
    transport = _FakeTransport()
    transport.answers = [_sent()]

    with pytest.raises(KeyError):
        asyncio.run(_offline_client(transport).edit_admin(
            types.InputPeerChat(1), types.InputUser(2, 3), pin_messages=True))

    assert transport.requests == []


def test_telethon_sends_the_status_alone_in_a_normal_group():
    """Why a right flag is refused next to an explicit `--is-admin` too: the
    request of a normal group carries the status only, whatever rights were
    asked for."""
    transport = _FakeTransport()
    transport.answers = [_sent(), _sent()]
    client = _offline_client(transport)

    asyncio.run(client.edit_admin(
        types.InputPeerChat(1), types.InputUser(2, 3), is_admin=False, pin_messages=True))
    asyncio.run(client.edit_admin(
        types.InputPeerChat(1), types.InputUser(2, 3), is_admin=True, pin_messages=False))

    assert [(type(request).__name__, request.is_admin) for request in transport.requests] == [
        ("EditChatAdminRequest", False), ("EditChatAdminRequest", True)]


@pytest.mark.parametrize("extra", [(), ("--pin-messages", "true"), ("--change-info", "true")])
def test_a_normal_group_without_an_explicit_is_admin_sends_nothing(
        monkeypatch, transport, capsys, extra):
    transport.input_peers = GROUP

    code, captured = _run(monkeypatch, capsys, *EDIT_ADMIN, *extra)

    # The peer has to be resolved to tell a group from a supergroup: one
    # client, and here no request, since the peers are scripted.
    assert (code, transport.requests) == (2, [])
    assert "Traceback" not in captured.err
    assert "--is-admin true" in captured.err and "--is-admin false" in captured.err


def test_only_the_lookup_of_the_peer_goes_out(monkeypatch, transport, capsys):
    """What the README promises, exactly: a username is resolved by a request
    of its own before the group can be told from a supergroup, and that lookup
    is all that reaches Telegram. The request that changes the status is not
    made."""
    transport.input_peers = {"peer": types.InputUser(2, 3)}
    transport.answers = [types.contacts.ResolvedPeer(
        peer=types.PeerChat(1), users=[], chats=[types.Chat(
            id=1, title="my group", photo=types.ChatPhotoEmpty(),
            participants_count=1, date=DATE, version=0)])]

    code, captured = _run(
        monkeypatch, capsys, *EDIT_ADMIN, "--entity", "mygroup", "--is-admin", "false",
        "--pin-messages", "true")

    assert code == 2
    assert [type(request).__name__ for request in transport.requests] == ["ResolveUsernameRequest"]
    assert "removes the admin status" in captured.err


@pytest.mark.parametrize("text, status", [("true", True), ("false", False)])
def test_a_normal_group_takes_the_explicit_overall_status(monkeypatch, transport, capsys, text, status):
    transport.input_peers = GROUP
    transport.answers = [_sent()]

    code, captured = _run(monkeypatch, capsys, *EDIT_ADMIN, "--is-admin", text)

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, EditChatAdminRequest)
    assert (request.chat_id, request.is_admin) == (1, status)
    _serialized(transport)


@pytest.mark.parametrize(
    "flags, outcome",
    [
        (("--is-admin", "false", "--pin-messages", "true"), "removes the admin status"),
        (("--is-admin", "true", "--pin-messages", "false"), "makes the user an admin with every right"),
        (("--is-admin", "true", "--title", "Boss"), "makes the user an admin with every right"),
        (("--kwargs-json", '{"is_admin": false, "invite_users": true}'), "removes the admin status"),
    ],
    ids=["false with a right", "true with a right withheld", "true with a title", "from JSON"],
)
def test_a_normal_group_sends_nothing_with_a_right_flag_next_to_an_explicit_is_admin(
        monkeypatch, transport, capsys, flags, outcome):
    """Telethon sends the status alone there: the flag would be dropped, and
    the status alone is the opposite of what was asked for."""
    transport.input_peers = GROUP

    code, captured = _run(monkeypatch, capsys, *EDIT_ADMIN, *flags)

    assert (code, transport.requests) == (2, [])
    assert "Traceback" not in captured.err
    assert "out of the request" in captured.err and outcome in captured.err
    assert "Nothing was changed" in captured.err
    assert ("--invite-users" if "kwargs" in flags[0] else flags[2]) in captured.err


def test_a_right_flag_at_null_is_no_right_flag(monkeypatch, transport, capsys):
    transport.input_peers = GROUP
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, *EDIT_ADMIN, "--is-admin", "true", "--pin-messages", "null")

    assert (code, captured.err) == (0, "")
    assert [request.is_admin for request in transport.requests] == [True]


RIGHTS = ("change_info", "post_messages", "edit_messages", "delete_messages", "ban_users",
          "invite_users", "pin_messages", "add_admins", "anonymous", "manage_call")


@pytest.mark.parametrize(
    "flag, granted",
    [
        ("--pin-messages true", ("pin_messages",)),
        # As telethon documents it: `is_admin` is the default for every right.
        ("--is-admin true", RIGHTS),
        # A right next to `--is-admin` is kept as it is given.
        ("--is-admin true --pin-messages false", tuple(name for name in RIGHTS if name != "pin_messages")),
        ("--is-admin false --pin-messages true", ("pin_messages",)),
    ],
)
def test_a_supergroup_keeps_its_rights_per_permission(monkeypatch, transport, capsys, flag, granted):
    transport.input_peers = SUPERGROUP
    transport.answers = [_sent()]

    code, captured = _run(monkeypatch, capsys, *EDIT_ADMIN, *flag.split(" "))

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, EditAdminRequest)
    assert tuple(name for name in RIGHTS if getattr(request.admin_rights, name) is True) == granted
    _serialized(transport)
