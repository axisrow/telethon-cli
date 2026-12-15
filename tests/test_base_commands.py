"""The base commands mean something in a single run (issue #16).

Without network: every client is a fake that writes down, in order, what was
done to it. The regressions of issue #28 run telethon's real methods on a real
client whose sender is a stub.
"""
import argparse
import inspect
import json

import pytest
from telethon import TelegramClient
from telethon.sessions import MemorySession

from telethon_cli import app, runtime
from telethon_cli.errors import CLIError


class _RecordingClient:
    def __init__(self, session, api_id, api_hash):
        self.events = []
        self.proxy = None
        self.sign_in_calls = []
        self.connected = False

    async def connect(self):
        self.events.append("connect")
        self.connected = True

    async def disconnect(self):
        self.events.append("disconnect")
        self.connected = False

    async def is_user_authorized(self):
        return False

    # A plain method, like `TelegramBaseClient.is_connected` (issue #28).
    def is_connected(self):
        self.events.append("is_connected")
        return self.connected

    def set_proxy(self, proxy):
        self.events.append("set_proxy")
        self.proxy = proxy


@pytest.fixture(autouse=True)
def _fake_gate(monkeypatch, tmp_path):
    """The fakes have no sender for the Floodgate to wrap."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)


def _use_clients(monkeypatch, client_class):
    """Makes every client the dispatcher creates a ``client_class``; returns them."""
    created = []

    def make_client(session, api_id, api_hash):
        client = client_class(session, api_id, api_hash)
        created.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return created


def test_is_connected_is_a_plain_method_in_telethon_and_in_the_fake():
    # The fake once answered with a coroutine, and so hid `await` over
    # telethon's bool (issue #28).
    assert not inspect.iscoroutinefunction(TelegramClient.is_connected)
    assert not inspect.iscoroutinefunction(_RecordingClient.is_connected)


def _base_command(method, kwargs=None):
    return runtime.run_public_command(
        argparse.Namespace(api_id=100, api_hash="hash", session=None, password=None, env_file=None),
        argparse.Namespace(
            name=method,
            dotted_path="telethon.client.telegrambaseclient.TelegramBaseClient." + method,
        ),
        [],
        dict(kwargs or {}),
    )


def test_base_is_connected_connects_first_and_answers_for_real(monkeypatch):
    created = _use_clients(monkeypatch, _RecordingClient)

    result = _base_command("is_connected")

    assert result is True
    # Connected for the check and not signed in: the answer is about the connection.
    assert created[0].events == ["connect", "is_connected", "disconnect"]
    assert created[0].sign_in_calls == []


def test_base_set_proxy_applies_the_url_and_connects_through_it(monkeypatch):
    created = _use_clients(monkeypatch, _RecordingClient)

    result = _base_command("set_proxy", {"proxy": "socks5://user:secret@localhost:1080"})

    assert result == {"proxy": "socks5://user:***@localhost:1080", "connected": True}
    assert created[0].proxy == ("socks5", "localhost", 1080, True, "user", "secret")
    assert created[0].events == ["set_proxy", "connect", "is_connected", "disconnect"]


def test_base_set_proxy_refuses_what_is_not_a_url_before_any_client(monkeypatch):
    created = _use_clients(monkeypatch, _RecordingClient)

    with pytest.raises(CLIError, match="--proxy must be a proxy URL"):
        _base_command("set_proxy", {"proxy": ["socks5", "localhost", 1080]})

    with pytest.raises(CLIError, match="--proxy must include a port"):
        _base_command("set_proxy", {"proxy": "socks5://localhost"})

    assert created == []


def test_base_set_proxy_reports_a_proxy_it_cannot_connect_through(monkeypatch):
    class _Unreachable(_RecordingClient):
        async def connect(self):
            self.events.append("connect")
            raise OSError("the proxy refused the connection")

    created = _use_clients(monkeypatch, _Unreachable)

    with pytest.raises(CLIError, match="Could not connect through socks5://localhost:1080: .*refused"):
        _base_command("set_proxy", {"proxy": "socks5://localhost:1080"})

    assert created[0].events == ["set_proxy", "connect", "disconnect"]


def test_base_is_connected_answers_false_when_the_connection_fails(monkeypatch, capsys):
    class _Unreachable(_RecordingClient):
        async def connect(self):
            self.events.append("connect")
            raise OSError("the network is down")

    created = _use_clients(monkeypatch, _Unreachable)

    assert _base_command("is_connected") is False
    # The reason is reported, and the client that never connected is released.
    assert "OSError: the network is down" in capsys.readouterr().err
    assert created[0].events == ["connect", "disconnect"]


def test_a_sign_in_command_still_raises_for_a_failed_connection(monkeypatch):
    """`false` is the contract of `is_connected` alone: the other commands that
    connect first report a failed connection as the error it is."""
    class _Unreachable(_RecordingClient):
        async def connect(self):
            self.events.append("connect")
            raise OSError("the network is down")

    _use_clients(monkeypatch, _Unreachable)

    with pytest.raises(OSError, match="the network is down"):
        _base_command("start")


# --- the real methods on a real client (issue #28) ---------------------------


class _StubSender:
    """Stands for telethon's MTProtoSender, of which only the door is used:
    ``TelegramBaseClient.is_connected`` reads its synchronous
    ``is_connected()``. Nothing goes to the wire."""

    def __init__(self):
        self.connected = False
        self.error = None  # what `connect` raises instead of connecting
        self.dropped = False  # `connect` returns, but the line is not up

    async def connect(self):
        if self.error is not None:
            raise self.error
        self.connected = not self.dropped

    def is_connected(self):
        return self.connected

    async def disconnect(self):
        self.connected = False


@pytest.fixture
def sender(monkeypatch):
    """Every client the CLI creates is a real ``TelegramClient`` on a
    ``MemorySession`` with the stub in place of telethon's sender:
    ``is_connected``, ``set_proxy`` and ``disconnect`` are telethon's own
    methods. Returns the stub, to script the connection."""
    stub = _StubSender()

    def make_client(session, api_id, api_hash, **options):
        client = TelegramClient(MemorySession(), api_id, api_hash, **options)
        client._sender = stub
        client.connect = stub.connect
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return stub


def _base_cli(capsys, *arguments):
    code = app.main([
        "base", *arguments,
        "--session", "qa", "--api-id", "100", "--api-hash", "hash", "--output", "json",
    ])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.mark.parametrize("dropped, connected", [(False, True), (True, False)], ids=["line-up", "line-down"])
def test_set_proxy_reports_what_the_sender_says(sender, capsys, dropped, connected):
    """A connection through the proxy that works ended with exit code 2 and
    `TypeError: object bool can't be used in 'await' expression`. The answer
    is read from telethon's own ``is_connected``, not assumed."""
    sender.dropped = dropped

    code, out, err = _base_cli(
        capsys, "set-proxy", "--proxy", "socks5://user:secret@localhost:1080")

    assert (code, err) == (0, "")
    assert json.loads(out) == {"proxy": "socks5://user:***@localhost:1080", "connected": connected}
    assert sender.connected is False  # released afterwards


def test_set_proxy_through_a_dead_proxy_is_refused_with_what_telethon_raises(sender, capsys):
    """After its last retry telethon raises `ConnectionError('Connection to
    Telegram failed N time(s)')`, an OSError, for a dead network and for a
    dead proxy alike."""
    sender.error = ConnectionError("Connection to Telegram failed 1 time(s)")

    code, out, err = _base_cli(capsys, "set-proxy", "--proxy", "socks5://localhost:1080")

    assert (code, out) == (2, "")
    assert err == ("Could not connect through socks5://localhost:1080: "
                   "ConnectionError: Connection to Telegram failed 1 time(s)\n")


@pytest.mark.parametrize("dropped", [False, True], ids=["line-up", "line-down"])
def test_is_connected_answers_what_the_sender_says(sender, capsys, dropped):
    """Read through telethon's own ``is_connected``, so the answer follows
    the line instead of being assumed from ``connect`` returning."""
    sender.dropped = dropped

    code, out, err = _base_cli(capsys, "is-connected")

    assert (code, err) == (0, "")
    assert json.loads(out) is (not dropped)


def test_is_connected_answers_false_when_the_connection_fails(sender, capsys):
    """README promises `false` for a connection that could not be made; the
    OSError out of ``connect`` came out as a traceback and exit code 1."""
    sender.error = ConnectionError("Connection to Telegram failed 1 time(s)")

    code, out, err = _base_cli(capsys, "is-connected")

    assert (code, out, err) == (
        0,
        "false\n",
        "Could not connect: ConnectionError: Connection to Telegram failed 1 time(s)\n",
    )
    assert sender.connected is False


def test_is_connected_keeps_exit_two_for_a_refused_configuration(sender, capsys):
    code, out, err = _base_cli(capsys, "is-connected", "--proxy", "socks://localhost")

    assert (code, out) == (2, "")
    assert err == "--proxy must use one of the schemes socks5, socks4, http (got 'socks://localhost')\n"
