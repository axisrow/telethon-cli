import argparse
import asyncio

import pytest
from telethon.client.auth import AuthMethods

from telethon_cli import app, runtime
from telethon_cli.errors import CLIError


def _namespace(**overrides):
    values = {
        "api_id": None,
        "api_hash": None,
        "session": None,
        "password": None,
        "env_file": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


class _FakeSentCode:
    phone_code_hash = "hash"


class _FakeClient:
    def __init__(self, session, api_id, api_hash):
        self.session = session
        self.api_id = api_id
        self.api_hash = api_hash
        self.authorized = False
        self.sign_in_calls = []
        self.send_code_calls = []
        self.log_out_calls = 0
        self.connected = False
        self.disconnected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def is_user_authorized(self):
        return self.authorized

    async def send_code_request(self, phone):
        self.send_code_calls.append(phone)
        return _FakeSentCode()

    async def sign_in(self, **kwargs):
        self.sign_in_calls.append(kwargs)
        self.authorized = True

    async def log_out(self):
        self.log_out_calls += 1
        self.authorized = False
        return True

    async def get_me(self):
        if not self.connected:
            raise RuntimeError("client is not connected")
        return {"id": 1}

    async def get_dialogs(self, *args, **kwargs):
        if not self.connected:
            raise RuntimeError("client is not connected")
        return [{"session": self.session, "args": args, "kwargs": kwargs}]

    def iter_messages(self, *args, **kwargs):
        if not self.connected:
            raise RuntimeError("client is not connected")

        async def _iterator():
            yield {"session": self.session, "args": args, "kwargs": kwargs, "index": 1}
            yield {"session": self.session, "args": args, "kwargs": kwargs, "index": 2}

        return _iterator()

    def is_connected(self):
        return self.connected

    def set_proxy(self, *args, **kwargs):
        return {"args": args, "kwargs": kwargs}

    async def __call__(self, request):
        return request

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.disconnect()
        return False


class _FakePasswordRequiredError(Exception):
    pass


def _command(name, dotted_path):
    return type("Command", (), {"name": name, "dotted_path": dotted_path})


@pytest.fixture(autouse=True)
def _clients_without_a_sender(monkeypatch):
    """These fakes have no sender for the Floodgate to wrap; it is exercised
    where the sender is faked on a real client (test_floodgate.py)."""
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)


def test_login_reuses_existing_authorized_session(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _FakeClient(session, api_id, api_hash)
        client.authorized = True
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    result = runtime.login(
        _namespace(api_id=100, api_hash="hash"),
    )

    assert result["authorized"] is True
    assert result["session"] == str(tmp_path / ".telethon-cli" / "session")
    assert created_clients[0].connected is True
    assert created_clients[0].disconnected is True


def test_login_prompts_for_phone_and_code_when_session_missing(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    prompts = iter(["+12025550123", "12345"])
    monkeypatch.setattr(runtime, "TelegramClient", _FakeClient)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(runtime, "_prompt", lambda _label, secret=False: next(prompts))

    result = runtime.login(
        _namespace(api_id=100, api_hash="hash"),
    )

    assert result["authorized"] is True
    assert result["session"] == str(tmp_path / ".telethon-cli" / "session")


def test_login_uses_password_from_config_for_2fa(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    class _PasswordClient(_FakeClient):
        async def sign_in(self, **kwargs):
            self.sign_in_calls.append(kwargs)
            if "password" in kwargs:
                self.authorized = True
                return
            raise _FakePasswordRequiredError()

    prompts = iter(["+12025550123", "12345"])
    monkeypatch.setattr(runtime, "TelegramClient", _PasswordClient)
    monkeypatch.setattr(runtime, "SessionPasswordNeededError", _FakePasswordRequiredError)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(runtime, "_prompt", lambda _label, secret=False: next(prompts))

    result = runtime.login(
        _namespace(api_id=100, api_hash="hash", password="secret"),
    )

    assert result["authorized"] is True


def test_logout_logs_out_authorized_session_and_removes_files(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    session_file = tmp_path / ".telethon-cli" / "session.session"
    session_file.parent.mkdir(parents=True)
    session_file.write_text("session", encoding="utf-8")
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _FakeClient(session, api_id, api_hash)
        client.authorized = True
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    result = runtime.logout(_namespace(api_id=100, api_hash="hash"))

    assert result == {
        "authorized": False,
        "logged_out": True,
        "session": str(tmp_path / ".telethon-cli" / "session"),
    }
    assert len(created_clients) == 1
    assert created_clients[0].log_out_calls == 1
    assert created_clients[0].disconnected is True
    assert not session_file.exists()


def test_logout_is_idempotent_when_session_file_is_missing(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _FakeClient(session, api_id, api_hash)
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    result = runtime.logout(_namespace(api_id=100, api_hash="hash"))

    assert result == {
        "authorized": False,
        "logged_out": False,
        "session": str(tmp_path / ".telethon-cli" / "session"),
    }
    assert created_clients == []


def test_public_command_uses_single_authorized_client_instance(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _FakeClient(session, api_id, api_hash)
        client.authorized = True
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    result = runtime.run_public_command(
        _namespace(api_id=100, api_hash="hash"),
        _command("get_me", "telethon.client.users.UserMethods.get_me"),
        [],
        {},
    )

    assert result == {"id": 1}
    assert len(created_clients) == 1
    assert created_clients[0].connected is True
    assert created_clients[0].disconnected is True


def test_public_command_get_dialogs_uses_active_client_instance(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _FakeClient(session, api_id, api_hash)
        client.authorized = True
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    result = runtime.run_public_command(
        _namespace(api_id=100, api_hash="hash"),
        _command("get_dialogs", "telethon.client.dialogs.DialogMethods.get_dialogs"),
        [],
        {"limit": 3},
    )

    assert result == [{"session": created_clients[0].session, "args": (), "kwargs": {"limit": 3}}]
    assert len(created_clients) == 1
    assert created_clients[0].connected is True
    assert created_clients[0].disconnected is True


def test_public_command_collects_async_iterators(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _FakeClient(session, api_id, api_hash)
        client.authorized = True
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    result = runtime.run_public_command(
        _namespace(api_id=100, api_hash="hash"),
        _command("iter_messages", "telethon.client.messages.MessageMethods.iter_messages"),
        [],
        {"entity": "me", "limit": 2},
    )

    assert result == [
        {"session": created_clients[0].session, "args": (), "kwargs": {"entity": "me", "limit": 2}, "index": 1},
        {"session": created_clients[0].session, "args": (), "kwargs": {"entity": "me", "limit": 2}, "index": 2},
    ]
    assert len(created_clients) == 1
    assert created_clients[0].connected is True
    assert created_clients[0].disconnected is True


def test_no_auto_connect_command_uses_single_client_instance(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created_clients = []

    def make_client(session, api_id, api_hash):
        client = _FakeClient(session, api_id, api_hash)
        created_clients.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    result = runtime.run_public_command(
        _namespace(api_id=100, api_hash="hash"),
        _command("disconnect", "telethon.client.telegrambaseclient.TelegramBaseClient.disconnect"),
        [],
        {},
    )

    assert result is None
    assert len(created_clients) == 1
    assert created_clients[0].connected is False
    assert created_clients[0].disconnected is True


def test_public_command_requires_interactive_terminal_without_saved_session(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "TelegramClient", _FakeClient)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)

    with pytest.raises(CLIError, match="Run `telethon-cli login`"):
        runtime.run_public_command(
            _namespace(api_id=100, api_hash="hash"),
            _command("get_me", "telethon.client.users.UserMethods.get_me"),
            [],
            {},
        )


# --- proxy wiring ----------------------------------------------------------


def test_create_client_passes_proxy_tuple_to_telegram_client(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    captured = {}

    def make_client(session, api_id, api_hash, **kwargs):
        captured["args"] = (session, api_id, api_hash)
        captured["kwargs"] = kwargs
        return _FakeClient(session, api_id, api_hash)

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    runtime.create_client(_namespace(
        api_id=100,
        api_hash="hash",
        proxy="socks5://user:secret@localhost:1080",
    ))

    assert captured["kwargs"] == {
        "proxy": ("socks5", "localhost", 1080, True, "user", "secret"),
    }


def test_create_client_decodes_percent_encoded_proxy_credentials(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    captured = {}

    def make_client(session, api_id, api_hash, **kwargs):
        captured["kwargs"] = kwargs
        return _FakeClient(session, api_id, api_hash)

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    runtime.create_client(_namespace(
        api_id=100,
        api_hash="hash",
        proxy="socks5://user:p%40ss@localhost:1080",
    ))

    proxy = captured["kwargs"]["proxy"]
    assert proxy[4] == "user"
    assert proxy[5] == "p@ss"


def test_create_client_omits_proxy_when_unset(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    captured = {}

    def make_client(session, api_id, api_hash, **kwargs):
        captured["kwargs"] = kwargs
        return _FakeClient(session, api_id, api_hash)

    monkeypatch.setattr(runtime, "TelegramClient", make_client)

    runtime.create_client(_namespace(api_id=100, api_hash="hash"))

    assert captured["kwargs"] == {}


def test_proxy_without_python_socks_raises_clear_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "python_socks", None)

    with pytest.raises(CLIError, match=r"telethon-cli\[proxy\]"):
        runtime.create_client(_namespace(
            api_id=100,
            api_hash="hash",
            proxy="socks5://localhost:1080",
        ))


# --- signing in (issue #15) --------------------------------------------------


class _NoSessionClient(_FakeClient):
    """A client whose session is not logged in."""

    def __init__(self, session, api_id, api_hash):
        super().__init__(session, api_id, api_hash)
        self.authorized = False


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


class _QrClient(_NoSessionClient):
    def __init__(self, session, api_id, api_hash, qr_login):
        super().__init__(session, api_id, api_hash)
        self.qr_login_result = qr_login

    async def qr_login(self, ignored_ids=None):
        return self.qr_login_result


def _use_clients(monkeypatch, client_class):
    """Makes every client the dispatcher creates a ``client_class``; returns them."""
    created = []

    def make_client(session, api_id, api_hash):
        client = client_class(session, api_id, api_hash)
        created.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return created


def _auth_command(method, kwargs):
    return runtime.run_public_command(
        _namespace(api_id=100, api_hash="hash"),
        _command(method, "telethon.client.auth.AuthMethods." + method),
        [],
        kwargs,
    )


def test_sign_in_methods_are_the_auth_methods_that_sign_in():
    assert runtime.SIGN_IN_METHODS == {"start", "sign_in", "sign_up", "send_code_request", "qr_login"}
    assert not runtime.SIGN_IN_METHODS & runtime.NO_AUTO_CONNECT_METHODS
    # Each one is a method telethon really has.
    assert all(callable(getattr(AuthMethods, name)) for name in runtime.SIGN_IN_METHODS)


def test_auth_sign_in_reaches_a_client_that_is_not_logged_in(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    created = _use_clients(monkeypatch, _NoSessionClient)

    _auth_command("sign_in", {"bot_token": "123:ABC"})

    client = created[0]
    # The command's own method signed in; the dispatcher did not start a phone login.
    assert client.sign_in_calls == [{"bot_token": "123:ABC"}]
    assert client.send_code_calls == []
    assert (client.authorized, client.disconnected) == (True, True)


def test_auth_send_code_request_only_sends_the_code(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    created = _use_clients(monkeypatch, _NoSessionClient)

    result = _auth_command("send_code_request", {"phone": "+12025550123"})

    assert result.phone_code_hash == "hash"
    assert created[0].send_code_calls == ["+12025550123"]
    assert created[0].sign_in_calls == []


def test_login_with_a_bot_token_signs_in_with_it(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    created = _use_clients(monkeypatch, _NoSessionClient)

    result = runtime.login(_namespace(api_id=100, api_hash="hash", bot_token="123:ABC"))

    assert result == {"authorized": True, "session": str(tmp_path / ".telethon-cli" / "session")}
    assert created[0].sign_in_calls == [{"bot_token": "123:ABC"}]
    assert created[0].send_code_calls == []
    assert created[0].disconnected is True


def test_login_with_a_bot_token_reuses_a_logged_in_session(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created = _use_clients(monkeypatch, _AuthorizedClient)

    result = runtime.login(_namespace(api_id=100, api_hash="hash", bot_token="123:ABC"))

    assert result["authorized"] is True
    assert created[0].sign_in_calls == []


def test_login_with_a_bot_token_fails_when_telethon_does_not_sign_in(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    class _RefusingClient(_NoSessionClient):
        async def sign_in(self, **kwargs):
            self.sign_in_calls.append(kwargs)  # and stays unauthorized

    created = _use_clients(monkeypatch, _RefusingClient)

    with pytest.raises(CLIError, match="Bot login failed"):
        runtime.login(_namespace(api_id=100, api_hash="hash", bot_token="123:ABC"))

    assert created[0].disconnected is True


def test_login_parser_accepts_a_bot_token():
    namespace = app.build_parser().parse_args(["login", "--bot-token", "123:ABC"])

    assert namespace.bot_token == "123:ABC"


def test_auth_qr_login_prints_the_link_and_waits_for_the_scan(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    qr_login = _QrLogin()
    monkeypatch.setattr(
        runtime, "TelegramClient", lambda s, a, h: _QrClient(s, a, h, qr_login))

    result = _auth_command("qr_login", {})

    # Without the wait the session would never be signed in.
    assert (result, qr_login.waited) == ({"id": 7}, True)
    assert qr_login.url in capsys.readouterr().err


def test_auth_qr_login_expires_as_a_cli_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    qr_login = _QrLogin(error=asyncio.TimeoutError())
    monkeypatch.setattr(
        runtime, "TelegramClient", lambda s, a, h: _QrClient(s, a, h, qr_login))

    with pytest.raises(CLIError, match="expired"):
        _auth_command("qr_login", {})


# --- base commands (issue #16) -----------------------------------------------


class _RecordingClient(_NoSessionClient):
    """Writes down, in order, what is done to it."""

    def __init__(self, session, api_id, api_hash):
        super().__init__(session, api_id, api_hash)
        self.events = []
        self.proxy = None

    async def connect(self):
        self.events.append("connect")
        self.connected = True

    async def disconnect(self):
        self.events.append("disconnect")
        self.connected = False
        self.disconnected = True

    async def is_connected(self):
        self.events.append("is_connected")
        return self.connected

    def set_proxy(self, proxy):
        self.events.append("set_proxy")
        self.proxy = proxy


def _base_command(method, kwargs=None):
    return runtime.run_public_command(
        _namespace(api_id=100, api_hash="hash"),
        _command(method, "telethon.client.telegrambaseclient.TelegramBaseClient." + method),
        [],
        dict(kwargs or {}),
    )


def test_base_is_connected_connects_first_and_answers_for_real(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created = _use_clients(monkeypatch, _RecordingClient)

    result = _base_command("is_connected")

    assert result is True
    # Connected for the check and not signed in: the answer is about the connection.
    assert created[0].events == ["connect", "is_connected", "disconnect"]
    assert created[0].sign_in_calls == []


def test_base_set_proxy_applies_the_url_and_connects_through_it(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created = _use_clients(monkeypatch, _RecordingClient)

    result = _base_command("set_proxy", {"proxy": "socks5://user:secret@localhost:1080"})

    assert result == {"proxy": "socks5://user:***@localhost:1080", "connected": True}
    assert created[0].proxy == ("socks5", "localhost", 1080, True, "user", "secret")
    assert created[0].events == ["set_proxy", "connect", "is_connected", "disconnect"]


def test_base_set_proxy_refuses_what_is_not_a_url_before_any_client(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    created = _use_clients(monkeypatch, _RecordingClient)

    with pytest.raises(CLIError, match="--proxy must be a proxy URL"):
        _base_command("set_proxy", {"proxy": ["socks5", "localhost", 1080]})

    with pytest.raises(CLIError, match="--proxy must include a port"):
        _base_command("set_proxy", {"proxy": "socks5://localhost"})

    assert created == []


def test_base_set_proxy_reports_a_proxy_it_cannot_connect_through(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    class _Unreachable(_RecordingClient):
        async def connect(self):
            self.events.append("connect")
            raise OSError("the proxy refused the connection")

    created = _use_clients(monkeypatch, _Unreachable)

    with pytest.raises(CLIError, match="Could not connect through socks5://localhost:1080: .*refused"):
        _base_command("set_proxy", {"proxy": "socks5://localhost:1080"})

    assert created[0].events == ["set_proxy", "connect", "disconnect"]
