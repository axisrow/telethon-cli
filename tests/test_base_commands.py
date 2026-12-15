"""The base commands mean something in a single run (issue #16).

Without network: every client is a fake that writes down, in order, what was
done to it.
"""
import argparse

import pytest

from telethon_cli import runtime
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

    async def is_connected(self):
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
