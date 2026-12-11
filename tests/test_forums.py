import asyncio
import datetime
import importlib
import json
import os
import sys
from types import ModuleType

import pytest
from telethon import TelegramClient, errors
from telethon.extensions import BinaryReader
from telethon.network.mtprotosender import RequestState
from telethon.sessions import MemorySession
from telethon.tl import types
from telethon.tl.functions.channels import CreateChannelRequest

from telethon_cli import app, forums, runtime


CHANNEL_ID = 1234
CHAT_ID = -(10**12 + CHANNEL_ID)  # the marked id every telethon-cli command accepts
CLIENT_FLAGS = ("--api-id", "12345", "--api-hash", "0123456789abcdef0123456789abcdef")
CREATE_FORUM = ("forums", "create", "--title", "QA forum", *CLIENT_FLAGS, "--session", "qa")
DATE = datetime.datetime(2026, 1, 1)
_CANCELLED = object()


def _returns(value):
    async def call(*args, **kwargs):
        return value

    return call


def _channel(forum=True):
    return types.Channel(
        id=CHANNEL_ID,
        title="QA forum",
        date=DATE,
        photo=types.ChatPhotoEmpty(),
        access_hash=777,
        megagroup=True,
        forum=True if forum else None,
    )


def _updates(*updates, chats=(_channel,)):
    """An `Updates` answer, read back from bytes the way telethon reads the wire."""
    payload = types.Updates(
        updates=list(updates),
        users=[],
        chats=[chat() if callable(chat) else chat for chat in chats],
        date=DATE,
        seq=0,
    )._bytes()
    return BinaryReader(payload).tgread_object()


def _created_topic(topic_id, title):
    service = types.MessageService(
        id=topic_id,
        peer_id=types.PeerChannel(CHANNEL_ID),
        date=DATE,
        action=types.MessageActionTopicCreate(title=title, icon_color=0),
    )
    return _updates(types.UpdateNewChannelMessage(message=service, pts=1, pts_count=1))


class _ReconnectableConnection:
    """A connection telethon would reconnect to without trouble, so that the
    decision not to reconnect is what the test observes."""

    async def connect(self, timeout=None):
        return

    async def disconnect(self):
        return


class _FakeTransport:
    """Stands in for telethon's MTProtoSender: every dispatched request is
    recorded and answered from a script (a result, an exception, or a callable
    that takes the request)."""

    def __init__(self):
        self.answers = []
        self.requests = []
        self.created = []
        self.senders = []
        self.connect_error = None
        self.entity = None
        self.entity_error = None
        self.resolved = []
        self.disconnected = False
        self.disconnect_error = None

    def send(self, request, ordered=False):
        self.requests.append(request)
        future = asyncio.get_running_loop().create_future()
        answer = self.answers.pop(0)
        if callable(answer):
            answer = answer(request)
        if answer is _CANCELLED:
            future.cancel()
        elif isinstance(answer, BaseException):
            future.set_exception(answer)
        else:
            future.set_result(answer)
        return future


@pytest.fixture
def transport(monkeypatch, tmp_path):
    """Routes the CLI onto a real TelegramClient whose sender is the fake."""
    monkeypatch.chdir(tmp_path)
    fake = _FakeTransport()

    async def connect():
        if fake.connect_error:
            raise fake.connect_error

    async def get_entity(entity):
        fake.resolved.append(entity)
        if fake.entity_error:
            raise fake.entity_error
        return fake.entity

    async def disconnect():
        fake.disconnected = True
        if fake.disconnect_error:
            raise fake.disconnect_error

    def make_client(session, api_id, api_hash, **options):
        # A real client keeps telethon's own request handling in the tested
        # path and yields its real sender for the connection-loss test; only
        # the session store and the sender are replaced.
        client = TelegramClient(MemorySession(), api_id, api_hash, **options)
        fake.senders.append(client._sender)
        client._sender = fake
        client.connect = connect
        client.is_user_authorized = _returns(True)
        client.get_entity = get_entity
        client.disconnect = disconnect
        fake.created.append((session, options))
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return fake


def test_create_forum_dispatches_one_private_forum_request(transport, capsys):
    transport.answers = [_updates(types.UpdateChannel(channel_id=CHANNEL_ID))]

    code = app.main([*CREATE_FORUM, "--output", "json"])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert json.loads(captured.out) == {"chat_id": CHAT_ID, "title": "QA forum"}
    (request,) = transport.requests
    assert isinstance(request, CreateChannelRequest)
    assert (request.title, request.about, request.megagroup, request.forum, request.broadcast) == (
        "QA forum",
        "",
        True,
        True,
        None,
    )
    assert not hasattr(request, "username")
    assert transport.created == [
        ("qa", {"request_retries": 0, "flood_sleep_threshold": 0, "auto_reconnect": False})
    ]
    assert transport.disconnected is True


def test_create_topic_dispatches_one_request_to_the_selected_forum(transport, capsys, monkeypatch):
    monkeypatch.setenv("TG_SESSION", "qa")
    transport.entity = _channel()
    transport.answers = [_created_topic(5, "Topic A")]

    code = app.main([
        "forums", "create-topic", "--forum", str(CHAT_ID), "--title", "Topic A",
        *CLIENT_FLAGS, "--output", "json",
    ])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert transport.resolved == [CHAT_ID]
    assert json.loads(captured.out) == {"chat_id": CHAT_ID, "topic_id": 5, "title": "Topic A"}
    (request,) = transport.requests
    assert type(request).__name__ == "CreateForumTopicRequest"
    assert request.title == "Topic A"
    assert types.InputPeerChannel(CHANNEL_ID, 777) in vars(request).values()


def test_create_topic_rejects_a_non_forum_target_without_sending(transport, capsys):
    transport.entity = _channel(forum=False)

    code = app.main([
        "forums", "create-topic", "--forum", str(CHAT_ID), "--title", "Topic A",
        *CLIENT_FLAGS, "--session", "qa",
    ])
    captured = capsys.readouterr()

    assert code == 2
    assert "{} is not a forum".format(CHAT_ID) in captured.err
    assert captured.out == ""
    assert transport.requests == []


def test_unresolvable_forum_sends_nothing(transport, capsys):
    transport.entity_error = ValueError(
        "Could not find the input entity for PeerChannel(channel_id={})".format(CHANNEL_ID)
    )

    code = app.main([
        "forums", "create-topic", "--forum", str(CHAT_ID), "--title", "Topic A",
        *CLIENT_FLAGS, "--session", "qa",
    ])
    captured = capsys.readouterr()

    assert code == 2
    assert "`forums create-topic` failed before the request was sent" in captured.err
    assert "Could not find the input entity" in captured.err
    assert transport.requests == []


@pytest.mark.parametrize(
    "argv",
    [
        ("forums", "create", "--title", "QA forum"),
        ("forums", "create-topic", "--forum", str(CHAT_ID), "--title", "Topic A"),
    ],
    ids=["create", "create-topic"],
)
def test_writes_need_an_explicitly_selected_account(transport, capsys, argv):
    code = app.main([*argv, *CLIENT_FLAGS])
    captured = capsys.readouterr()

    assert code == 2
    assert "needs an explicitly selected account" in captured.err
    assert captured.out == ""
    assert transport.created == []
    assert transport.requests == []


@pytest.mark.parametrize(
    "answer, message",
    [
        (
            lambda request: errors.ChannelsTooMuchError(request),
            "ChannelsTooMuchError: You have joined too many channels/supergroups",
        ),
        (
            lambda request: errors.FloodWaitError(request, capture=30),
            "FloodWaitError: A wait of 30 seconds is required",
        ),
    ],
    ids=["rejected", "flood-wait"],
)
def test_telegram_rejection_writes_nothing_and_is_not_retried(transport, capsys, answer, message):
    transport.answers = [answer]

    code = app.main(CREATE_FORUM)
    captured = capsys.readouterr()

    assert code == 2
    assert "Telegram rejected `forums create`" in captured.err
    assert message in captured.err
    assert captured.out == ""
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "answer, cause",
    [
        (
            lambda request: ConnectionError("Connection to Telegram failed"),
            "ConnectionError: Connection to Telegram failed",
        ),
        (asyncio.TimeoutError(), "TimeoutError"),
        # telethon would re-send this six times before giving up on its own.
        (
            lambda request: errors.RpcCallFailError(request),
            "ValueError: Request was unsuccessful 1 time(s)",
        ),
        (_CANCELLED, "the connection was lost before an answer arrived"),
        (lambda request: KeyboardInterrupt(), "interrupted after the request was sent"),
    ],
    ids=["connection-lost", "timeout", "server-error", "request-cancelled", "interrupted"],
)
def test_unconfirmed_write_is_reported_as_uncertain_and_never_retried(
    transport, capsys, monkeypatch, answer, cause
):
    monkeypatch.setattr(asyncio, "sleep", _returns(None))
    transport.answers = [answer]

    code = app.main(CREATE_FORUM)
    captured = capsys.readouterr()

    assert code == 3
    assert captured.out == ""
    assert captured.err.startswith("Uncertain outcome of `forums create`")
    assert cause in captured.err
    assert "Nothing was retried" in captured.err
    assert len(transport.requests) == 1


def test_lost_connection_fails_the_pending_write_instead_of_resending_it(transport):
    """One level below the CLI fake: telethon's real sender, built by the CLI
    with the write options, must not requeue a request it already sent."""
    transport.answers = [_updates(types.UpdateChannel(channel_id=CHANNEL_ID))]
    assert app.main(CREATE_FORUM) == 0
    (sender,) = transport.senders

    async def connection_dropped():
        # The test session has no key yet; a reconnect on a real one would
        # succeed, so give the sender one to keep that path open.
        sender.auth_key.key = os.urandom(256)
        state = RequestState(CreateChannelRequest(title="QA forum", about=""))
        sender._pending_state[state.msg_id] = state
        sender._connection = _ReconnectableConnection()
        sender._user_connected = True
        await sender._reconnect(ConnectionError("Connection reset by peer"))
        return state.future

    future = asyncio.run(connection_dropped())

    assert future.done()
    assert isinstance(future.exception(), ConnectionError)


def test_accepted_request_without_an_id_is_uncertain(transport, capsys):
    transport.answers = [_updates(types.UpdateChannel(channel_id=CHANNEL_ID), chats=())]

    code = app.main(CREATE_FORUM)
    captured = capsys.readouterr()

    assert code == 3
    assert captured.out == ""
    assert "Uncertain outcome of `forums create`: Telegram accepted the request" in captured.err
    assert len(transport.requests) == 1


def test_failure_while_connecting_is_an_ordinary_error(transport, capsys):
    transport.connect_error = ConnectionError("Connection to Telegram failed 5 time(s)")

    code = app.main(CREATE_FORUM)
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert "`forums create` failed before the request was sent: ConnectionError" in captured.err
    assert transport.requests == []


def test_failed_disconnect_does_not_hide_a_confirmed_write(transport, capsys):
    transport.answers = [_updates(types.UpdateChannel(channel_id=CHANNEL_ID))]
    transport.disconnect_error = OSError("disk full")

    code = app.main([*CREATE_FORUM, "--output", "json"])
    captured = capsys.readouterr()

    assert code == 0
    assert json.loads(captured.out) == {"chat_id": CHAT_ID, "title": "QA forum"}
    assert captured.err == "Warning: could not disconnect cleanly: OSError: disk full\n"


def test_failed_disconnect_does_not_hide_the_original_error(transport, capsys):
    transport.entity = _channel(forum=False)
    transport.disconnect_error = OSError("disk full")

    code = app.main([
        "forums", "create-topic", "--forum", str(CHAT_ID), "--title", "Topic A",
        *CLIENT_FLAGS, "--session", "qa",
    ])
    captured = capsys.readouterr()

    assert code == 2
    assert "{} is not a forum".format(CHAT_ID) in captured.err
    assert "Warning: could not disconnect cleanly: OSError: disk full" in captured.err


def test_empty_title_is_rejected_without_a_client(transport, capsys):
    code = app.main([*CREATE_FORUM[:-2], "--title", "   ", "--session", "qa"])

    assert code == 2
    assert "The title must not be empty" in capsys.readouterr().err
    assert transport.created == []


@pytest.fixture
def telethon_without_forum_support():
    """Reloads `forums` the way `app` imports it on an older telethon: the
    module must import, only the forum commands may be unavailable."""
    real_types = sys.modules["telethon.tl.types"]
    sys.modules["telethon.tl.types"] = ModuleType("telethon.tl.types")
    try:
        importlib.reload(forums)
    finally:
        sys.modules["telethon.tl.types"] = real_types
    yield
    importlib.reload(forums)


@pytest.mark.parametrize(
    "argv",
    [
        CREATE_FORUM,
        ("forums", "create-topic", "--forum", str(CHAT_ID), "--title", "Topic A", *CLIENT_FLAGS, "--session", "qa"),
    ],
    ids=["create", "create-topic"],
)
def test_telethon_without_forum_support_disables_only_the_forum_commands(
    telethon_without_forum_support, transport, capsys, argv
):
    code = app.main(argv)
    captured = capsys.readouterr()

    assert code == 2
    assert "Forum commands need a telethon with forum topics support" in captured.err
    assert captured.out == ""
    assert transport.created == []
    # The rest of the CLI keeps working with that module imported.
    assert app.main(["registry", "public", "--output", "json"]) == 0
