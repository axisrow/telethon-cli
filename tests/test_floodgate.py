"""The shared Floodgate in front of every request, offline (issue #8).

A fake sender stands in for telethon's MTProtoSender and the gate runs on a
fake clock: a wait is observed without sleeping or touching Telegram.
"""
import asyncio
import datetime
import json

import pytest
from telethon import TelegramClient, functions, types
from telethon.sessions import MemorySession
from telethon_floodgate import TelegramRateLimitGate, attach_rpc_gate

from telethon_cli import app, runtime


CLIENT_FLAGS = ["--api-id", "12345", "--api-hash", "0123456789abcdef0123456789abcdef", "--session", "qa"]
# The first command anyone runs. `--session qa` is also the key of the
# account's buckets in the gate.
GET_ME = ["users", "get-me", *CLIENT_FLAGS, "--output", "json"]
CREATE_FORUM = ["forums", "create", "--title", "QA forum", *CLIENT_FLAGS]
# A basic group is answered from its id alone, so the writes need no session cache.
ADD_MEMBER = ["chats", "add-member", "--entity", "-4321", "--user", "me", *CLIENT_FLAGS]
EXPORT_INVITE = ["chats", "export-invite", "--entity", "-4321", *CLIENT_FLAGS]


class _Clock:
    """The gate's clock and its sleep: sleeping only moves the clock."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []  # (started at, seconds)

    async def sleep(self, seconds):
        self.sleeps.append((self.now, seconds))
        self.now += seconds


class _FakeTransport:
    """Stands in for telethon's MTProtoSender: records when each request
    reached it and answers every one with ``answer`` (a value, or a callable
    of the request)."""

    def __init__(self, clock):
        self.clock = clock
        self.dispatched = []  # (clock time, request)
        self.answer = None

    def send(self, request, ordered=False):
        self.dispatched.append((self.clock.now, request))
        future = asyncio.get_running_loop().create_future()
        future.set_result(self.answer(request) if callable(self.answer) else self.answer)
        return future


class _Offline:
    def __init__(self):
        self.clock = _Clock()
        self.transport = _FakeTransport(self.clock)
        self.gate = TelegramRateLimitGate(
            time_func=lambda: self.clock.now,
            jitter_func=lambda low, high: 0.0,  # a deferral is exactly what was recorded
        )
        self.connects = 0

    def dispatched(self):
        return [(at, type(request).__name__) for at, request in self.transport.dispatched]


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """Routes the CLI onto a real TelegramClient whose sender is the fake,
    with the shared gate on the fake clock."""
    monkeypatch.chdir(tmp_path)
    state = _Offline()
    monkeypatch.setattr(runtime, "TelegramRateLimitGate", lambda: state.gate)

    def attach(client, gate, account, **options):
        options["sleep"] = state.clock.sleep
        return attach_rpc_gate(client, gate, account, **options)

    monkeypatch.setattr(runtime, "attach_rpc_gate", attach)

    async def connect():
        state.connects += 1

    async def nothing():
        return None

    def make_client(session, api_id, api_hash, **options):
        client = TelegramClient(MemorySession(), api_id, api_hash, **options)
        client._sender = state.transport
        client.connect = connect
        client.disconnect = nothing
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return state


def _answer(request):
    """What Telegram answers the authorization check and `users get-me`."""
    if isinstance(request, functions.updates.GetStateRequest):
        return types.updates.State(0, 0, datetime.datetime(2026, 1, 1), 0, 0)
    if isinstance(request, functions.users.GetUsersRequest):
        return [types.User(id=42, access_hash=777, first_name="QA")]
    raise AssertionError("unexpected request {}".format(type(request).__name__))


def test_requests_are_dispatched_at_once_when_the_gate_asks_for_no_wait(offline, capsys):
    offline.transport.answer = _answer

    code = app.main(GET_ME)

    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["id"] == 42
    assert captured.err == ""
    assert offline.dispatched() == [(0.0, "GetStateRequest"), (0.0, "GetUsersRequest")]
    assert offline.clock.sleeps == []
    assert offline.connects == 1


def test_recorded_wait_holds_the_first_request_back_and_dispatch_resumes_after_it(offline, capsys):
    offline.transport.answer = _answer
    # The account's hour of `default` requests (60) is spent with 50 seconds
    # of it left: the authorization check, the very first request, has to wait.
    offline.gate.commit_batch("qa", [("default", None)] * 60)
    offline.clock.now = 3550.0

    code = app.main(GET_ME)

    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["id"] == 42
    assert captured.err == ""
    assert offline.clock.sleeps == [(3550.0, 50.0)]
    assert offline.dispatched() == [(3600.0, "GetStateRequest"), (3600.0, "GetUsersRequest")]


def test_wait_longer_than_the_shared_transient_limit_is_refused_and_not_sent(offline, capsys):
    offline.transport.answer = _answer
    offline.gate.commit_batch("qa", [("default", None)] * 60)

    code = app.main(GET_ME)

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err == (
        "Floodgate: rpc GetStateRequest deferred by gate; not dispatched, retry in 3600.0s\n"
    )
    assert offline.dispatched() == []
    assert offline.clock.sleeps == []


def test_missing_floodgate_fails_the_command_before_it_connects(monkeypatch, offline, capsys):
    monkeypatch.setattr(runtime, "TelegramRateLimitGate", None)
    offline.transport.answer = _answer

    code = app.main(GET_ME)

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "pip install 'telethon-cli[floodgate]'" in captured.err
    assert offline.dispatched() == []
    assert offline.connects == 0


def test_floodgate_that_cannot_initialize_fails_the_command_before_it_connects(monkeypatch, offline, capsys):
    def broken_attach(client, gate, account, **options):
        raise RuntimeError("client is already attached to an rpc dispatch gate")

    monkeypatch.setattr(runtime, "attach_rpc_gate", broken_attach)
    offline.transport.answer = _answer

    code = app.main(GET_ME)

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err == (
        "Floodgate protection could not be initialized (RuntimeError: client is already "
        "attached to an rpc dispatch gate), and no request is sent without it.\n"
    )
    assert offline.dispatched() == []
    assert offline.connects == 0


def test_write_the_gate_refuses_is_reported_as_not_sent(offline, capsys):
    offline.transport.answer = _answer
    # Channel lifecycle allows three requests per five minutes, all spent.
    offline.gate.commit_batch("qa", [("channel_lifecycle", None)] * 3)

    code = app.main(CREATE_FORUM)

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err == (
        "Floodgate: rpc CreateChannelRequest deferred by gate; not dispatched, retry in 300.0s\n"
    )
    assert [name for _, name in offline.dispatched()] == ["GetStateRequest"]


def _chat_write_answer(request):
    """What Telegram answers the authorization check and a write on a basic group."""
    if isinstance(request, functions.messages.AddChatUserRequest):
        return types.Updates([], [], [], datetime.datetime(2026, 1, 1), 0)
    if isinstance(request, functions.messages.ExportChatInviteRequest):
        return types.ChatInviteExported(
            link="https://t.me/+qa-link", admin_id=42, date=datetime.datetime(2026, 1, 1))
    return _answer(request)


@pytest.mark.parametrize(
    "argv, rpc",
    [(ADD_MEMBER, "AddChatUserRequest"), (EXPORT_INVITE, "ExportChatInviteRequest")],
    ids=["add-member", "export-invite"],
)
def test_chat_writes_are_priced_as_admin_actions(offline, capsys, argv, rpc):
    offline.transport.answer = _chat_write_answer
    # The account's minute of admin actions (10), the budget of the related
    # `InviteToChannelRequest`, is spent ten seconds ago: the write waits for
    # the window instead of running free in the permissive `default` bucket.
    offline.gate.commit_batch("qa", [("admin_action", None)] * 10)
    offline.clock.now = 10.0

    code = app.main(argv)

    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert offline.dispatched() == [(10.0, "GetStateRequest"), (60.0, rpc)]
    assert offline.clock.sleeps == [(10.0, 50.0)]
