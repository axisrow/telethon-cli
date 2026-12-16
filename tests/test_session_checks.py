"""A check answers for the session as it is, without signing it in (issue #32).

Without network: a real ``TelegramClient`` whose sender answers every request
with Telegram's 401 for a key that is not signed in, and writes down what was
asked for.
"""
import asyncio
import builtins
import datetime

import pytest
from telethon import errors, TelegramClient
from telethon.sessions import MemorySession
from telethon.tl import functions, types

from telethon_cli import app, runtime


class _Transport:
    """Stands in for telethon's MTProtoSender: records every request and answers
    it with what ``answer`` gives (a result, or an exception)."""

    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def send(self, request, ordered=False):
        self.requests.append(request)
        future = asyncio.get_running_loop().create_future()
        answer = self.answer(request) if callable(self.answer) else self.answer
        if isinstance(answer, BaseException):
            future.set_exception(answer)
        else:
            future.set_result(answer)
        return future


def _signed_out_answer(request):
    return errors.AuthKeyUnregisteredError(request)


def _signed_in_answer(request):
    """What Telegram answers a signed-in key to the two requests of these tests."""
    if isinstance(request, functions.updates.GetStateRequest):
        return types.updates.State(
            pts=1, qts=0, seq=0, unread_count=0,
            date=datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc))
    return [types.User(id=7, is_self=True, first_name="QA")]


@pytest.fixture(autouse=True)
def transport(monkeypatch, project_root):
    """Every client the CLI creates, in every test of this module, is a real one
    whose session Telegram answers as not signed in — never one that could
    reach the network. ``transport.answer`` changes what Telegram says."""
    transport = _Transport(_signed_out_answer)

    def make_client(session, api_id, api_hash, **options):
        client = TelegramClient(MemorySession(), api_id, api_hash, **options)
        client._sender = transport

        async def nothing():
            pass  # no network: the connection is the sender's stand-in

        client.connect = nothing
        client.disconnect = nothing
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make_client)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    return transport


@pytest.fixture
def no_input(monkeypatch):
    """Nothing may be read from the user: a prompt, ``input()`` and ``getpass``
    all fail the test."""
    def forbidden(*_args, **_kwargs):
        raise AssertionError("the command tried to read input")

    monkeypatch.setattr(runtime, "_prompt", forbidden)
    monkeypatch.setattr(builtins, "input", forbidden)
    monkeypatch.setattr(runtime.getpass, "getpass", forbidden)


def _run(monkeypatch, capsys, *arguments, tty=False):
    """One ``users`` command through the real CLI: (exit code, stdout, stderr)."""
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: tty)
    code = app.main([
        "users", *arguments, "--api-id", "100", "--api-hash", "hash", "--output", "json"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _asked(transport):
    return [type(request).__name__ for request in transport.requests]


@pytest.mark.parametrize("tty", [False, True])
def test_is_user_authorized_answers_for_the_session_and_starts_no_login(
        transport, no_input, monkeypatch, capsys, tty):
    code, out, err = _run(monkeypatch, capsys, "is-user-authorized", tty=tty)

    # `false` is the answer, not a reason to sign in: asked once, read nothing.
    assert (code, out, err) == (0, "false\n", "")
    assert _asked(transport) == ["GetStateRequest"]

    transport.requests.clear()
    transport.answer = _signed_in_answer

    code, out, err = _run(monkeypatch, capsys, "is-user-authorized", tty=tty)

    assert (code, out, err) == (0, "true\n", "")
    assert _asked(transport) == ["GetStateRequest"]


@pytest.mark.parametrize("tty", [False, True])
@pytest.mark.parametrize("method", ["get-me", "is-bot"])
def test_no_auto_login_gives_telethons_own_answer_of_an_unsigned_session(
        transport, no_input, monkeypatch, capsys, tty, method):
    code, out, err = _run(monkeypatch, capsys, method, "--no-auto-login", tty=tty)

    assert (code, out, err) == (0, "null\n", "")
    # Only the method's own request: never the sign-in check, and no code.
    assert _asked(transport) == ["GetUsersRequest"]


def test_without_the_flag_the_automatic_login_is_still_what_a_command_does(
        transport, monkeypatch, capsys):
    """Only the flag separates the two modes: by default a command that needs a
    signed-in session still signs in first, asking where there is a terminal."""
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)

    code, out, err = _run(monkeypatch, capsys, "get-me")

    assert (code, out) == (2, "")
    assert "Run `telethon-cli login`" in err

    prompts = []

    def phone(label, secret=False):
        prompts.append(label)
        return "+12025550123"

    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(runtime, "_prompt", phone)

    # With a terminal the automatic login starts: it asks for the phone and
    # requests the code, which this Telegram refuses like everything else.
    with pytest.raises(errors.AuthKeyUnregisteredError):
        _run(monkeypatch, capsys, "get-me", tty=True)

    assert prompts == ["Telegram phone number: "]
    assert "SendCodeRequest" in _asked(transport)


def test_a_peer_resolved_locally_needs_no_signed_in_session(
        transport, no_input, monkeypatch, capsys):
    code, out, err = _run(
        monkeypatch, capsys, "get-peer-id", "--peer", "-1001234567890", "--no-auto-login")

    assert (code, out, err) == (0, "-1001234567890\n", "")

    code, out, err = _run(
        monkeypatch, capsys, "get-input-entity", "--peer", "me", "--no-auto-login")

    assert (code, err) == (0, "")
    assert out == '{\n  "_": "InputPeerSelf"\n}\n'
    # Both were answered without asking Telegram anything.
    assert transport.requests == []


def test_a_peer_resolved_over_the_network_names_what_it_needs(
        transport, no_input, monkeypatch, capsys):
    code, out, err = _run(
        monkeypatch, capsys, "get-input-entity", "--peer", "@channel", "--no-auto-login")

    assert (code, out) == (2, "")
    assert "--no-auto-login" in err and "not signed in" in err
    # Asked once, over the network, and answered by Telegram's refusal.
    assert _asked(transport) == ["ResolveUsernameRequest"]


def test_a_peer_id_of_me_needs_the_account_and_names_the_flag(
        transport, no_input, monkeypatch, capsys):
    """`me` has no id of its own: telethon asks for the account's, and is left
    with nothing where the session is not signed in."""
    code, out, err = _run(monkeypatch, capsys, "get-peer-id", "--peer", "me", "--no-auto-login")

    assert (code, out) == (2, "")
    assert "drop --no-auto-login" in err
    assert _asked(transport) == ["GetUsersRequest"]
