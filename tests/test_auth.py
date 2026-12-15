"""Signing in: the auth commands and `login --bot-token` (issues #15, #33, #34).

Without network: every client is a fake that writes down what it was asked;
`auth start` runs telethon's real method on one.
"""
import argparse
import asyncio
import builtins
import json
import os

import pytest
from telethon import errors, types
from telethon.client.auth import AuthMethods

from telethon_cli import app, runtime, serialization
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

    async def get_me(self, input_peer=False):
        return types.User(id=7, first_name="QA") if self.authorized else None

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
    """The fakes have no sender for the Floodgate to wrap. A test that forgot
    to give its fake fails here, instead of reaching Telegram for real."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)

    def real_client(*_args, **_kwargs):
        raise AssertionError("a real TelegramClient would reach the network: give the test a fake one")

    monkeypatch.setattr(runtime, "TelegramClient", real_client)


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


def test_login_with_a_bot_token_signs_in_with_it(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    created = _use_clients(monkeypatch, _FakeClient)

    result = runtime.login(_namespace(bot_token="123:ABC"))

    assert result == {
        "authorized": True,
        "signed_in": True,
        "session": str(tmp_path / ".telethon-cli" / "session"),
    }
    assert created[0].sign_in_calls == [{"bot_token": "123:ABC"}]
    assert created[0].send_code_calls == []
    assert created[0].disconnected is True
    assert capsys.readouterr().err == ""  # signed in: nothing to warn about


def test_login_with_a_bot_token_reuses_a_logged_in_session(monkeypatch, capsys):
    created = _use_clients(monkeypatch, _AuthorizedClient)

    result = runtime.login(_namespace(bot_token="123:ABC"))

    assert result["authorized"] is True
    # The account was not changed, and the command says so (issue #34).
    assert result["signed_in"] is False
    assert created[0].sign_in_calls == []
    err = capsys.readouterr().err
    assert "the token was not used and the account was not changed" in err
    assert "123:ABC" not in err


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


# --- the steps of a sign-in, one command each (issue #33) --------------------

PHONE = "+12025550123"
PARSED_PHONE = "12025550123"  # what telethon asks Telegram for: no `+`


def _forbidden(*_args, **_kwargs):
    raise AssertionError("the command tried to read input")


def _no_terminal(monkeypatch):
    """No terminal: nothing can be read from the user."""
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(builtins, "input", _forbidden)
    monkeypatch.setattr(runtime.getpass, "getpass", _forbidden)
    monkeypatch.setattr(runtime, "_prompt", _forbidden)


def _terminal(monkeypatch, answers=()):
    """A terminal: ``answers`` goes to telethon's ``input()``, in order."""
    answers = iter(answers)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda _prompt="": next(answers))


def _cli(capsys, *arguments):
    """One command line through ``app.main``: (exit code, stdout, stderr)."""
    code = app.main([*arguments, "--api-id", "100", "--api-hash", "hash", "--output", "json"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _sign_in_with_code(*extra):
    return ("auth", "sign-in", "--phone", PHONE, "--code", "12345",
            "--phone-code-hash", "hash", *extra)


class _TelethonSignedOut:
    """What telethon's own sign-in methods read of a client that is not signed in."""
    _parse_phone_and_hash = AuthMethods._parse_phone_and_hash
    _phone = None
    _phone_code_hash = {}
    code_requests = []

    async def get_me(self, input_peer=False):
        return None

    async def send_code_request(self, phone):
        self.code_requests.append(phone)
        return types.auth.SentCode(
            type=types.auth.SentCodeTypeApp(length=5), phone_code_hash="telegrams-hash")


def test_the_hash_of_send_code_request_is_what_the_next_command_signs_in_with(
        monkeypatch, capsys, project_root):
    """Two commands are two clients: the hash telethon kept for the first is
    not there for the second, so the second takes it as a flag."""
    created = _use_clients(monkeypatch, _SentByTelegramClient)
    _no_terminal(monkeypatch)

    code, out, _err = _cli(capsys, "auth", "send-code-request", "--phone", PHONE)

    assert code == 0
    # What Telegram answered, as `send-code-request` gives it (abridged).
    sent = json.loads(out)
    assert (sent["_"], sent["phone_code_hash"], sent["type"]) == (
        "SentCode", "telegrams-hash", {"_": "SentCodeTypeApp", "length": 5})
    assert created[0].send_code_calls == [PHONE]

    code, out, err = _cli(
        capsys, "auth", "sign-in", "--phone", PHONE, "--code", "12345",
        "--phone-code-hash", "telegrams-hash")

    assert (code, err) == (0, "")
    second = created[1]
    assert second is not created[0]
    assert (second.send_code_calls, second.sign_in_calls) == (
        # A numeric code reads as the number telethon's `int | str` admits.
        [], [{"phone": PHONE, "code": 12345, "phone_code_hash": "telegrams-hash"}])


def test_sign_in_with_a_bot_token_keeps_the_account_of_a_signed_in_session(
        monkeypatch, capsys, project_root):
    """The third way to ask for a bot login: telethon's own sign_in answers with
    the account that is signed in already, and the token is never sent."""
    class _SignedInAsAnotherAccount(_FakeClient):
        sign_in = AuthMethods.sign_in
        _phone = None
        _phone_code_hash = {}
        user = types.User(id=7, first_name="QA")

        async def get_me(self, input_peer=False):
            return self.user

        async def __call__(self, request):
            raise AssertionError("the token was sent: " + type(request).__name__)

    _use_clients(monkeypatch, _SignedInAsAnotherAccount)
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, "auth", "sign-in", "--bot-token", "123:ABC")

    assert (code, json.loads(out)["id"]) == (0, 7)
    assert "the token was not used and the account was not changed" in err
    assert "123:ABC" not in err


def test_a_sign_in_with_a_phone_alone_sends_the_code_like_send_code_request():
    """telethon's own `sign_in`, asked for a phone and nothing else: the code
    request is what it does."""
    client = _TelethonSignedOut()

    sent = asyncio.run(AuthMethods.sign_in(client, PHONE))

    assert sent.phone_code_hash == "telegrams-hash"
    assert client.code_requests == [PHONE]  # telethon parses it in `send_code_request`


def test_telethon_itself_refuses_a_code_without_the_hash_of_the_client_that_asked():
    """The refusal the CLI makes before a client exists is telethon's own, made
    earlier: without the hash it keeps in memory, `sign_in` stops."""
    with pytest.raises(ValueError, match="phone_code_hash"):
        asyncio.run(AuthMethods.sign_in(_TelethonSignedOut(), PHONE, "12345"))


@pytest.mark.parametrize("arguments, missing", [
    (["--phone", PHONE, "--code", "12345"], "--phone-code-hash"),
    (["--args-json", json.dumps([PHONE, "12345"])], "--phone-code-hash"),
    (["--code", "12345", "--phone-code-hash", "hash"], "--phone"),
    (["--args-json", '[null, "12345"]', "--kwargs-json", '{"phone_code_hash": "hash"}'], "--phone"),
    ([], "--bot-token"),
])
def test_an_incomplete_sign_in_is_refused_before_a_client_exists(
        monkeypatch, capsys, project_root, arguments, missing):
    created = _use_clients(monkeypatch, _FakeClient)
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, "auth", "sign-in", *arguments)

    assert (code, out) == (2, "")
    assert missing in err and "Nothing was sent" in err
    assert created == []


class _SentByTelegramClient(_FakeClient):
    """A fresh session, which Telegram answers with a real ``SentCode``."""

    async def send_code_request(self, phone):
        self.send_code_calls.append(phone)
        return types.auth.SentCode(
            type=types.auth.SentCodeTypeApp(length=5), phone_code_hash="telegrams-hash")


class _TwoStepClient(_FakeClient):
    """An account with 2FA: telethon takes a code only as far as the password,
    whatever else the call carries."""

    async def sign_in(self, **kwargs):
        self.sign_in_calls.append(kwargs)
        if "code" in kwargs:
            raise errors.SessionPasswordNeededError(request=None)
        if kwargs["password"] == "wrong-one":
            raise errors.PasswordHashInvalidError(request=None)
        self.authorized = True
        return types.User(id=7, first_name="QA")


@pytest.mark.parametrize("where", ["--password", "--2fa-password"])
def test_a_sign_in_that_reaches_2fa_goes_on_with_the_password_given(
        monkeypatch, capsys, project_root, where):
    created = _use_clients(monkeypatch, _TwoStepClient)
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, *_sign_in_with_code(where, "s3cret"))

    assert (code, err) == (0, "")
    assert json.loads(out)["id"] == 7
    # The password went after the code; no second code was asked for.
    assert len(created[0].sign_in_calls) == 2
    assert created[0].sign_in_calls[-1] == {"password": "s3cret"}
    assert created[0].send_code_calls == []


def test_a_sign_in_that_reaches_2fa_asks_for_the_password_on_a_terminal(
        monkeypatch, capsys, project_root):
    created = _use_clients(monkeypatch, _TwoStepClient)
    asked = []
    _terminal(monkeypatch)
    monkeypatch.setattr(
        runtime.getpass, "getpass", lambda label: asked.append(label) or "typed-password")

    code, out, _err = _cli(capsys, *_sign_in_with_code())

    assert (code, json.loads(out)["id"]) == (0, 7)
    assert asked == ["Telegram 2FA password: "]  # asked for the password, never echoed
    assert created[0].sign_in_calls[-1] == {"password": "typed-password"}


def test_a_sign_in_that_reaches_2fa_without_a_password_stops_with_the_next_step(
        monkeypatch, capsys, project_root):
    created = _use_clients(monkeypatch, _TwoStepClient)
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, *_sign_in_with_code())

    assert (code, out) == (2, "")
    assert "auth sign-in --password" in err
    # Not retried on its own: one attempt, and no second code.
    assert len(created[0].sign_in_calls) == 1 and created[0].send_code_calls == []


def test_the_next_step_a_login_without_a_password_names_is_a_command_of_its_own(
        monkeypatch, capsys, project_root):
    """What the refusal tells a script to run: the password alone, as the next command."""
    created = _use_clients(monkeypatch, _TwoStepClient)
    _no_terminal(monkeypatch)

    _cli(capsys, *_sign_in_with_code())
    code, out, err = _cli(capsys, "auth", "sign-in", "--password", "s3cret")

    assert (code, err, json.loads(out)["id"]) == (0, "", 7)
    assert created[1] is not created[0]
    assert (created[1].send_code_calls, created[1].sign_in_calls) == ([], [{"password": "s3cret"}])


def test_a_rejected_2fa_password_is_refused_without_repeating_it(
        monkeypatch, capsys, project_root):
    _use_clients(monkeypatch, _TwoStepClient)
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, *_sign_in_with_code("--password", "wrong-one"))

    assert (code, out) == (2, "")
    assert "rejected the 2FA password" in err and "wrong-one" not in err


def _qr_login_that_ends_with(monkeypatch, error):
    """Every client answers `qr_login` with a link whose `wait` raises ``error``."""
    created = []

    def make_client(session, api_id, api_hash):
        client = _QrClient(session, api_id, api_hash, _QrLogin(error=error))
        created.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return created


@pytest.mark.parametrize("how", ["--2fa-password", "terminal", "neither"])
def test_a_qr_login_that_reaches_2fa_is_handled_like_a_sign_in(
        monkeypatch, capsys, project_root, how):
    created = _qr_login_that_ends_with(monkeypatch, errors.SessionPasswordNeededError(request=None))
    asked = []
    if how == "terminal":
        _terminal(monkeypatch)
        monkeypatch.setattr(
            runtime.getpass, "getpass", lambda label: asked.append(label) or "typed-password")
    else:
        _no_terminal(monkeypatch)

    code, out, err = _cli(
        capsys, "auth", "qr-login", *(("--2fa-password", "s3cret") if how == "--2fa-password" else ()))

    if how == "neither":
        assert (code, out) == (2, "")
        assert "auth sign-in --password" in err
        assert created[0].sign_in_calls == []
    else:
        assert code == 0
        assert created[0].sign_in_calls == [
            {"password": "typed-password" if how == "terminal" else "s3cret"}]
    assert asked == (["Telegram 2FA password: "] if how == "terminal" else [])


class _Edit2FaClient(_AuthorizedClient):
    """telethon's contract of ``edit_2fa``: a new recovery address needs the code
    Telegram emails, which only a callback can answer."""

    def __init__(self, session, api_id, api_hash):
        super().__init__(session, api_id, api_hash)
        self.confirmed_with = None

    async def edit_2fa(self, current_password=None, new_password=None, *, hint="",
                       email=None, email_code_callback=None):
        if email and not callable(email_code_callback):
            raise ValueError("email present without email_code_callback")
        self.confirmed_with = email_code_callback(5) if email else None
        return True


def _edit_2fa(monkeypatch, capsys, *arguments):
    created = _use_clients(monkeypatch, _Edit2FaClient)
    code, out, err = _cli(
        capsys, "auth", "edit-2fa", "--new-password", "s3cret", "--email", "qa@example.org", *arguments)
    return created, code, out, err


def test_edit_2fa_with_an_email_sends_nothing_where_nothing_can_read_the_code(
        monkeypatch, capsys, project_root):
    _no_terminal(monkeypatch)

    created, code, out, err = _edit_2fa(monkeypatch, capsys)

    assert (code, out) == (2, "")
    assert "--email" in err and "Nothing was sent" in err
    assert created == []


def test_edit_2fa_with_an_email_asks_for_the_code_on_a_terminal(monkeypatch, capsys, project_root):
    _terminal(monkeypatch)
    asked = []
    monkeypatch.setattr(
        runtime, "_prompt", lambda label, secret=False: asked.append(label) or "54321")

    created, code, out, _err = _edit_2fa(monkeypatch, capsys)

    assert (code, out) == (0, "true\n")
    assert asked == ["Confirmation code Telegram sent to qa@example.org: "]
    assert created[0].confirmed_with == "54321"


def test_edit_2fa_with_an_email_uses_the_callback_it_is_given(monkeypatch, capsys, project_root):
    """A callable of the user's own (through `$call` in developer mode) needs no terminal."""
    created = _use_clients(monkeypatch, _Edit2FaClient)
    _no_terminal(monkeypatch)

    result = runtime.run_public_command(
        _namespace(), argparse.Namespace(
            name="edit_2fa", group="auth", cli_name="edit-2fa",
            dotted_path="telethon.client.auth.AuthMethods.edit_2fa"),
        [], {"new_password": "s3cret", "email": "qa@example.org",
             "email_code_callback": lambda length: "from the callback"})

    assert result is True
    assert created[0].confirmed_with == "from the callback"


def test_an_empty_email_code_confirms_nothing(monkeypatch, capsys, project_root):
    _terminal(monkeypatch)
    monkeypatch.setattr(runtime, "_prompt", lambda label, secret=False: "")

    created, code, out, err = _edit_2fa(monkeypatch, capsys)

    assert (code, out) == (2, "")
    assert "email confirmation code is required" in err
    assert created[0].confirmed_with is None


def test_telethon_itself_refuses_an_email_without_a_callback_before_any_request():
    with pytest.raises(ValueError, match="email present without email_code_callback"):
        asyncio.run(AuthMethods.edit_2fa(
            _TelethonSignedOut(), None, "s3cret", email="qa@example.org"))


# --- `auth start` answers with the account, not with the client (issue #34) ---


class _StartClient:
    """Telethon's real ``start`` on a client whose sign-in steps are scripted."""
    start = AuthMethods.start
    _start = AuthMethods._start

    def __init__(self, session, api_id, api_hash, user=None):
        self.user = user  # the account the session is signed in as, or None
        self.sign_in_calls = []
        self.send_code_calls = []

    @property
    def loop(self):
        return asyncio.get_running_loop()

    def is_connected(self):
        return True

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return self.user is not None

    async def get_me(self, input_peer=False):
        return self.user

    async def send_code_request(self, phone, force_sms=False):
        self.send_code_calls.append(phone)
        return _SentCode()

    async def sign_in(self, *args, **kwargs):
        # telethon passes the phone by position: `sign_in(phone, code=...)`
        call = dict(zip(("phone",), args), **kwargs)
        self.sign_in_calls.append(call)
        if "bot_token" in call:
            self.user = types.User(id=int(call["bot_token"].partition(":")[0]), first_name="Bot")
        elif self.user is None:
            self.user = types.User(id=7, first_name="QA")
        return self.user


class _TwoStepStartClient(_StartClient):
    async def sign_in(self, *args, **kwargs):
        call = dict(zip(("phone",), args), **kwargs)
        if "code" in call:
            self.sign_in_calls.append(call)
            raise errors.SessionPasswordNeededError(request=None)
        return await super().sign_in(*args, **kwargs)


class _RejectingStartClient(_TwoStepStartClient):
    async def sign_in(self, *args, **kwargs):
        call = dict(zip(("phone",), args), **kwargs)
        if "password" in call:
            self.sign_in_calls.append(call)
            raise errors.PasswordHashInvalidError(request=None)
        return await super().sign_in(*args, **kwargs)


def _start_clients(monkeypatch, client_class=_StartClient, user=None):
    created = []

    def make_client(session, api_id, api_hash, **_options):
        client = client_class(session, api_id, api_hash, user)
        created.append(client)
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    return created


def test_auth_start_keeps_stdout_to_the_one_result_and_the_dialogue_off_it(
        monkeypatch, capsys, project_root):
    created = _start_clients(monkeypatch)
    _terminal(monkeypatch, answers=[PHONE, "12345"])

    code, out, err = _cli(capsys, "auth", "start")

    # stdout parses as it is: one document, with no line of telethon's around it.
    result = json.loads(out)
    assert code == 0
    assert (result["authorized"], result["signed_in"], result["user"]["id"]) == (True, True, 7)
    assert result["session"] == str(project_root / ".telethon-cli" / "session")
    assert "Signed in successfully as QA" in err
    assert (created[0].send_code_calls, created[0].sign_in_calls) == (
        [PARSED_PHONE], [{"phone": PARSED_PHONE, "code": "12345"}])


def test_auth_start_on_a_signed_in_session_answers_the_account_and_signs_nothing_in(
        monkeypatch, capsys, project_root):
    created = _start_clients(monkeypatch, user=types.User(id=7, first_name="QA"))
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, "auth", "start")

    result = json.loads(out)
    assert (code, result["signed_in"], result["user"]["id"]) == (0, False, 7)
    assert "signed in as QA (id 7) already; nothing was signed in" in err
    assert (created[0].send_code_calls, created[0].sign_in_calls) == ([], [])


def test_auth_start_with_a_bot_token_needs_no_terminal(monkeypatch, capsys, project_root):
    created = _start_clients(monkeypatch)
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, "auth", "start", "--bot-token", "123:ABC-DEF")

    assert (code, err) == (0, "")
    assert json.loads(out)["signed_in"] is True
    assert created[0].sign_in_calls == [{"bot_token": "123:ABC-DEF"}]


@pytest.mark.parametrize("signed_in_as, said", [
    (types.User(id=7, first_name="Someone"),
     "the token was not used and the account was not changed"),
    (types.User(id=123, first_name="Bot"), "signed in as this bot (id 123) already"),
])
def test_auth_start_with_a_bot_token_keeps_the_account_of_a_signed_in_session(
        monkeypatch, capsys, project_root, signed_in_as, said):
    created = _start_clients(monkeypatch, user=signed_in_as)
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, "auth", "start", "--bot-token", "123:ABC-DEF")

    result = json.loads(out)
    assert (code, result["signed_in"], result["user"]["id"]) == (0, False, signed_in_as.id)
    assert said in err
    # The token was neither used nor printed.
    assert created[0].sign_in_calls == [] and "123:ABC-DEF" not in out + err


# A callable a flag can carry (developer mode): any that answers without a
# terminal will do for the tests.
CODE_CALLBACK = '{"$ref": "os.getcwd"}'


@pytest.mark.parametrize("arguments, asked", [
    ([], "phone number and the login code"),
    (["--phone", PHONE], "login code"),
    (["--code-callback", CODE_CALLBACK], "phone number"),
])
def test_auth_start_without_a_terminal_sends_no_code(
        monkeypatch, capsys, project_root, arguments, asked):
    """telethon's `start` would send the code and only then fail reading what
    it reads by hand: the phone number and the code, wherever they are not
    given. A code callback answers the code only (review of PR #64)."""
    created = _start_clients(monkeypatch)
    _no_terminal(monkeypatch)
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    code, out, err = _cli(capsys, "auth", "start", *arguments)

    assert (code, out) == (2, "")
    assert "would read the {} from a terminal".format(asked) in err
    assert "No code was sent" in err and "auth send-code-request" in err
    # Not one request: no code was asked for, and nothing was signed in.
    assert (created[0].send_code_calls, created[0].sign_in_calls) == ([], [])


def test_auth_start_with_a_phone_and_a_code_callback_needs_no_terminal(
        monkeypatch, capsys, project_root):
    """The sign-in by phone that asks nothing by hand: both answers are given."""
    created = _start_clients(monkeypatch)
    _no_terminal(monkeypatch)
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    code, out, _err = _cli(
        capsys, "auth", "start", "--phone", PHONE, "--code-callback", CODE_CALLBACK)

    assert code == 0
    assert json.loads(out)["signed_in"] is True
    # A phone given as text reaches telethon's methods as it was typed.
    assert (created[0].send_code_calls, created[0].sign_in_calls) == (
        [PHONE], [{"phone": PHONE, "code": os.getcwd()}])


@pytest.mark.parametrize("where", ["--2fa-password", "neither"])
def test_auth_start_by_callback_reaching_2fa_without_a_terminal_names_the_next_step(
        monkeypatch, capsys, project_root, where):
    """The 2FA step of `start` is the one `sign-in` and `qr-login` take: the
    password given, or exit 2 naming `auth sign-in --password` — not a generic
    refusal after the code was accepted."""
    created = _start_clients(monkeypatch, client_class=_TwoStepStartClient)
    _no_terminal(monkeypatch)
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    code, out, err = _cli(
        capsys, "auth", "start", "--phone", PHONE, "--code-callback", CODE_CALLBACK,
        *((where, "s3cret") if where == "--2fa-password" else ()))

    if where == "--2fa-password":
        assert code == 0
        assert created[0].sign_in_calls[-1] == {"phone": PHONE, "password": "s3cret"}
    else:
        assert (code, out) == (2, "")
        assert "auth sign-in --password" in err
        assert created[0].sign_in_calls == [{"phone": PHONE, "code": os.getcwd()}]


def test_auth_start_with_a_phone_and_a_bot_token_is_refused_not_a_traceback(
        monkeypatch, capsys, project_root):
    _start_clients(monkeypatch, user=types.User(id=7, first_name="QA"))
    _no_terminal(monkeypatch)

    code, out, err = _cli(capsys, "auth", "start", "--phone", PHONE, "--bot-token", "123:ABC")

    assert (code, out) == (2, "")
    assert "Both a phone and a bot token" in err


def test_auth_start_whose_answer_ends_on_an_empty_stdin_is_refused_not_a_traceback(
        monkeypatch, capsys, project_root):
    """A callback of the user's reads stdin where it is empty, or a terminal
    is closed at a prompt: the login stops with a `CLIError`, exit code 2."""
    created = _start_clients(monkeypatch)
    _no_terminal(monkeypatch)

    def read_the_code():
        raise EOFError

    with pytest.raises(CLIError, match="auth start. read an answer and stdin ended"):
        runtime.run_public_command(
            _namespace(), argparse.Namespace(
                name="start", group="auth", cli_name="start",
                dotted_path="telethon.client.auth.AuthMethods.start"),
            [], {"phone": PHONE, "code_callback": read_the_code})

    # The code had been sent for; nothing was signed in.
    assert (created[0].send_code_calls, created[0].sign_in_calls) == ([PHONE], [])


@pytest.mark.parametrize("where", ["--password", "--2fa-password"])
def test_auth_start_that_reaches_2fa_goes_on_with_the_password_given(
        monkeypatch, capsys, project_root, where):
    created = _start_clients(monkeypatch, client_class=_TwoStepStartClient)
    _terminal(monkeypatch, answers=[PHONE, "12345"])

    code, out, err = _cli(capsys, "auth", "start", where, "s3cret")

    assert code == 0
    assert json.loads(out)["signed_in"] is True
    assert created[0].sign_in_calls[-1] == {"phone": PARSED_PHONE, "password": "s3cret"}


def test_auth_start_that_reaches_2fa_asks_for_the_password_on_a_terminal(
        monkeypatch, capsys, project_root):
    created = _start_clients(monkeypatch, client_class=_TwoStepStartClient)
    asked = []
    _terminal(monkeypatch, answers=[PHONE, "12345"])
    monkeypatch.setattr(
        runtime.getpass, "getpass", lambda label: asked.append(label) or "typed-password")

    code, out, _err = _cli(capsys, "auth", "start")

    assert code == 0
    assert asked == ["Telegram 2FA password: "]
    assert created[0].sign_in_calls[-1] == {"phone": PARSED_PHONE, "password": "typed-password"}


def test_auth_start_with_a_rejected_2fa_password_is_refused_without_repeating_it(
        monkeypatch, capsys, project_root):
    created = _start_clients(monkeypatch, client_class=_RejectingStartClient)
    _terminal(monkeypatch, answers=[PHONE, "12345"])
    monkeypatch.setattr(runtime.getpass, "getpass", lambda _label: "wrong-one")

    code, out, err = _cli(capsys, "auth", "start")

    # telethon's own three attempts, then the refusal; the password is not repeated.
    assert (code, out) == (2, "")
    assert "rejected the 2FA password" in err and "wrong-one" not in err
    assert len(created[0].sign_in_calls) == 4  # the code, then the password three times
