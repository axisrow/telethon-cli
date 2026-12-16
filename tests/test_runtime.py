import argparse
import asyncio
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from telethon import TelegramClient
from telethon.sessions import SQLiteSession
from telethon.tl import types
from telethon.tl.functions.messages import GetHistoryRequest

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

    # Nothing was ever connected: the command says so, and telethon's
    # disconnect does not run as the command's method (issue #27). The
    # shutdown still releases the client.
    assert result == {"connected": False, "disconnected": False}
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


def test_create_client_passes_client_tuning_and_write_options_win(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    captured = {}

    def make_client(session, api_id, api_hash, **kwargs):
        captured["kwargs"] = kwargs
        return _FakeClient(session, api_id, api_hash)

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    monkeypatch.setenv("TG_TIMEOUT", "2.5")
    monkeypatch.setenv("TG_AUTO_RECONNECT", "true")

    runtime.create_client(
        _namespace(api_id=100, api_hash="hash"),
        auto_reconnect=False,
    )

    assert captured["kwargs"] == {"timeout": 2.5, "auto_reconnect": False}


# --- `get-messages` reads one message by default (issue #30) ------------------

DATE = datetime.datetime(2026, 1, 1)


def _message(message_id):
    return types.Message(
        id=message_id,
        peer_id=types.PeerUser(user_id=1),
        date=DATE,
        message="hello",
    )


def _page(*messages):
    # A slice: a plain Messages answer would end the paging by itself.
    return types.messages.MessagesSlice(
        count=100, messages=list(messages), chats=[], users=[], topics=[])


def _run_messages(monkeypatch, transport, capsys, *arguments):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([
        "messages", *arguments,
        "--session", "qa", "--api-id", "100", "--api-hash", "hash", "--output", "json",
    ])
    return code, capsys.readouterr()


def test_get_messages_entity_without_limit_reads_one_message(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    last_page = _page()
    transport.answers = [_page(_message(5000)), last_page]

    code, captured = _run_messages(
        monkeypatch, transport, capsys, "get-messages", "--entity", "me")

    assert (code, captured.err) == (0, "")
    # One page of one message: the rest of the history was never asked for.
    (request,) = transport.requests
    assert isinstance(request, GetHistoryRequest)
    assert request.limit == 1
    assert transport.answers == [last_page]


def test_get_messages_positional_argument_reads_one_message_too(monkeypatch, transport, capsys):
    """Flags and JSON take the same default. Telethon substitutes 1 when it
    receives a single positional argument, so `--args-json` must not become
    the odd one out."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_page(_message(5000)), _page()]

    code, captured = _run_messages(
        monkeypatch, transport, capsys, "get-messages", "--args-json", '["me"]')

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, GetHistoryRequest)
    assert request.limit == 1


def test_get_messages_explicit_null_limit_still_reads_everything(monkeypatch, transport, capsys):
    """`--limit null` is None, not missing: an explicit request for the whole
    history, and telethon pages it."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_page(_message(5000)), _page()]

    code, captured = _run_messages(
        monkeypatch, transport, capsys, "get-messages", "--entity", "me", "--limit", "null")

    assert (code, captured.err) == (0, "")
    assert len(transport.requests) == 2
    assert transport.requests[0].limit == 100


def test_get_messages_a_number_limit_reads_that_many(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_page(_message(3))]

    code, captured = _run_messages(
        monkeypatch, transport, capsys, "get-messages", "--entity", "me", "--limit", "5")

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert request.limit == 5


def test_get_messages_zero_limit_sends_only_the_total_probe(monkeypatch, transport, capsys):
    """0 is a number, not a missing limit: telethon sends one probe for the
    total and stops."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_page(_message(3))]

    code, captured = _run_messages(
        monkeypatch, transport, capsys, "get-messages", "--entity", "me", "--limit", "0")

    assert (code, captured.err) == (0, "")
    assert len(transport.requests) == 1


def test_get_messages_min_id_max_id_range_keeps_the_range_default(monkeypatch, transport, capsys):
    """A min_id+max_id pair keeps telethon's own default: limit None, the
    whole range — the first page asks for 100, not for 1."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_page(_message(7))]

    code, captured = _run_messages(
        monkeypatch, transport, capsys,
        "get-messages", "--entity", "me", "--min-id", "5", "--max-id", "10")

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, GetHistoryRequest)
    assert request.limit == 100


def test_iter_messages_keeps_its_own_default(monkeypatch, transport, capsys):
    """`iter-messages` without --limit still pages: that is its documented
    semantics, and only `get-messages` gets the safe default."""
    transport.input_peers = {"me": types.InputPeerSelf()}
    transport.answers = [_page(_message(5000)), _page()]

    code, captured = _run_messages(
        monkeypatch, transport, capsys, "iter-messages", "--entity", "me")

    assert (code, captured.err) == (0, "")
    assert transport.requests[0].limit == 100


# --- the saved update state survives disconnect and failed connects (#27) ---


def _seed_update_state(path, pts=122, qts=3, seq=17):
    """Plants a saved update position in a fresh temporary SQLite session."""
    session = SQLiteSession(str(path))
    session.set_update_state(0, types.updates.State(
        pts=pts,
        qts=qts,
        date=datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc),
        seq=seq,
        unread_count=0,
    ))
    session.save()
    session.close()


def _saved_update_state(path):
    """Reads the update position back from the SQLite file, once it is closed."""
    session = SQLiteSession(str(path))
    try:
        state = session.get_update_state(0)
    finally:
        session.close()
    if state is None:
        return None
    return (state.pts, state.qts, state.seq)


def test_base_disconnect_reports_nothing_to_disconnect_and_keeps_the_session(
        monkeypatch, tmp_path):
    """Issue #27, in a fresh process: `base disconnect` honestly reports that
    a process that never connected has nothing to disconnect, and the saved
    update position survives the run byte for byte."""
    for key in ("TG_SESSION", "TG_PROXY", "TG_API_ID", "TG_API_HASH"):
        monkeypatch.delenv(key, raising=False)
    session = tmp_path / "acct.session"
    _seed_update_state(session)
    before = session.read_bytes()

    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(runtime.__file__).resolve().parents[1])
    process = subprocess.run(
        [sys.executable, "-m", "telethon_cli", "base", "disconnect",
         "--session", str(session), "--api-id", "100", "--api-hash", "hash",
         "--output", "json"],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
    )

    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == {"connected": False, "disconnected": False}
    assert _saved_update_state(session) == (122, 3, 17)
    assert session.read_bytes() == before


@pytest.mark.parametrize("method", ["is_connected", "connect"])
def test_failed_connect_keeps_the_saved_update_state(monkeypatch, tmp_path, method):
    """Issue #27: an early connect failure must not overwrite the session's
    saved positions with the empty state of the client that never connected."""
    session = tmp_path / "acct.session"
    _seed_update_state(session)

    async def refuse_connect(self):
        raise OSError("the network is down")

    monkeypatch.setattr(TelegramClient, "connect", refuse_connect)

    def run():
        return runtime.run_public_command(
            _namespace(api_id=100, api_hash="hash", session=str(session)),
            _command(method, "telethon.client.telegrambaseclient.TelegramBaseClient." + method),
            [],
            {},
        )

    if method == "is_connected":
        # `false` is the command's answer for a connection that could not be
        # made (issue #28), and the guard still runs under it.
        assert run() is False
    else:
        with pytest.raises(OSError, match="the network is down"):
            run()

    assert _saved_update_state(session) == (122, 3, 17)


def test_connected_client_teardown_still_saves_its_update_state(tmp_path):
    """The guard must not swallow the normal save: a client that holds an
    update state persists it through the usual disconnect."""
    session = tmp_path / "acct.session"
    _seed_update_state(session)

    client = runtime.create_client(_namespace(
        api_id=100, api_hash="hash", session=str(session)))
    # What a real connect leaves behind: the login's GetState in the box.
    client._message_box.set_state(types.updates.State(
        pts=130,
        qts=4,
        date=datetime.datetime(2026, 12, 2, tzinfo=datetime.timezone.utc),
        seq=20,
        unread_count=0,
    ))

    asyncio.run(runtime._disconnect(client))

    assert _saved_update_state(session) == (130, 4, 20)
