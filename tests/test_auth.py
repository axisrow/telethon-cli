"""Signing in: the auth commands and `login --bot-token` (issue #15).

Without network: every client is a fake that writes down what it was asked.
"""
import argparse
import asyncio

import pytest
from telethon.client.auth import AuthMethods

from telethon_cli import app, runtime
from telethon_cli.errors import CLIError


class _SentCode:
    phone_code_hash = "hash"


class _FakeClient:
    """A client whose session is not logged in."""

    def __init__(self, session, api_id, api_hash):
        self.session = session
        self.authorized = False
        self.sign_in_calls = []
        self.send_code_calls = []
        self.connected = False
        self.disconnected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False
        self.disconnected = True

    async def is_user_authorized(self):
        return self.authorized

    async def send_code_request(self, phone):
        self.send_code_calls.append(phone)
        return _SentCode()

    async def sign_in(self, **kwargs):
        self.sign_in_calls.append(kwargs)
        self.authorized = True


class _AuthorizedClient(_FakeClient):
    def __init__(self, session, api_id, api_hash):
        super().__init__(session, api_id, api_hash)
        self.authorized = True


class _QrLogin:
    """Stands for telethon's QRLogin: a link, and `wait` for the scan."""

    url = "https://t.me/login?token=abc"
    expires = "2026-12-31 00:00:00+00:00"

    def __init__(self, error=None):
        self.error = error
        self.waited = False

    async def wait(self):
        self.waited = True
        if self.error is not None:
            raise self.error
        return {"id": 7}


class _QrClient(_FakeClient):
    def __init__(self, session, api_id, api_hash, qr_login):
        super().__init__(session, api_id, api_hash)
        self.qr_login_result = qr_login

    async def qr_login(self, ignored_ids=None):
        return self.qr_login_result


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


def _namespace(**overrides):
    values = {"api_id": 100, "api_hash": "hash", "session": None, "password": None, "env_file": None}
    values.update(overrides)
    return argparse.Namespace(**values)


def _auth_command(method, kwargs):
    return runtime.run_public_command(
        _namespace(),
        argparse.Namespace(
            name=method, dotted_path="telethon.client.auth.AuthMethods." + method),
        [],
        kwargs,
    )


def test_sign_in_methods_are_the_auth_methods_that_sign_in():
    assert runtime.SIGN_IN_METHODS == {"start", "sign_in", "sign_up", "send_code_request", "qr_login"}
    assert not runtime.SIGN_IN_METHODS & runtime.NO_AUTO_CONNECT_METHODS
    # Each one is a method telethon really has.
    assert all(callable(getattr(AuthMethods, name)) for name in runtime.SIGN_IN_METHODS)


def test_auth_sign_in_reaches_a_client_that_is_not_logged_in(monkeypatch):
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    created = _use_clients(monkeypatch, _FakeClient)

    _auth_command("sign_in", {"bot_token": "123:ABC"})

    client = created[0]
    # The command's own method signed in; the dispatcher did not start a phone login.
    assert client.sign_in_calls == [{"bot_token": "123:ABC"}]
    assert client.send_code_calls == []
    assert (client.authorized, client.disconnected) == (True, True)


def test_auth_send_code_request_only_sends_the_code(monkeypatch):
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    created = _use_clients(monkeypatch, _FakeClient)

    result = _auth_command("send_code_request", {"phone": "+12025550123"})

    assert result.phone_code_hash == "hash"
    assert created[0].send_code_calls == ["+12025550123"]
    assert created[0].sign_in_calls == []


def test_login_with_a_bot_token_signs_in_with_it(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    created = _use_clients(monkeypatch, _FakeClient)

    result = runtime.login(_namespace(bot_token="123:ABC"))

    assert result == {"authorized": True, "session": str(tmp_path / ".telethon-cli" / "session")}
    assert created[0].sign_in_calls == [{"bot_token": "123:ABC"}]
    assert created[0].send_code_calls == []
    assert created[0].disconnected is True


def test_login_with_a_bot_token_reuses_a_logged_in_session(monkeypatch):
    created = _use_clients(monkeypatch, _AuthorizedClient)

    result = runtime.login(_namespace(bot_token="123:ABC"))

    assert result["authorized"] is True
    assert created[0].sign_in_calls == []


def test_login_with_a_bot_token_fails_when_telethon_does_not_sign_in(monkeypatch):
    class _RefusingClient(_FakeClient):
        async def sign_in(self, **kwargs):
            self.sign_in_calls.append(kwargs)  # and stays unauthorized

    created = _use_clients(monkeypatch, _RefusingClient)

    with pytest.raises(CLIError, match="Bot login failed"):
        runtime.login(_namespace(bot_token="123:ABC"))

    assert created[0].disconnected is True


def test_login_parser_accepts_a_bot_token():
    namespace = app.build_parser().parse_args(["login", "--bot-token", "123:ABC"])

    assert namespace.bot_token == "123:ABC"


def test_auth_qr_login_prints_the_link_and_waits_for_the_scan(monkeypatch, capsys):
    qr_login = _QrLogin()
    monkeypatch.setattr(
        runtime, "TelegramClient", lambda s, a, h: _QrClient(s, a, h, qr_login))

    result = _auth_command("qr_login", {})

    # Without the wait the session would never be signed in.
    assert (result, qr_login.waited) == ({"id": 7}, True)
    assert qr_login.url in capsys.readouterr().err


def test_auth_qr_login_expires_as_a_cli_error(monkeypatch):
    qr_login = _QrLogin(error=asyncio.TimeoutError())
    monkeypatch.setattr(
        runtime, "TelegramClient", lambda s, a, h: _QrClient(s, a, h, qr_login))

    with pytest.raises(CLIError, match="expired"):
        _auth_command("qr_login", {})
