"""The read-only interface, offline (issue #70).

Without network: the read is the CLI's own ``messages get-messages`` on a
real ``TelegramClient`` whose sender is the scripted ``transport`` fixture,
reached through real HTTP requests to the interface. Every id, hash and
token here is synthetic.
"""
import datetime
import http.client
import json
import os
import socket
import struct
import threading
from pathlib import Path

import pytest
from telethon import errors, types
from telethon.tl.functions.messages import GetHistoryRequest

from telethon_cli import readonly, runtime, serialization
from telethon_cli.errors import CLIError

ROOT = Path(__file__).resolve().parents[1]
DATE = datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)
CHAT = -(10**12 + 1234)  # the one approved chat, a supergroup by its id
CHAT_PEER = types.InputPeerChannel(1234, 777)
TOKEN = "synthetic-read-token"
API_HASH = "synthetic-api-hash"
SESSION = "synthetic-session"
ENVIRONMENT = {
    "TG_API_ID": "100",
    "TG_API_HASH": API_HASH,
    "TG_SESSION": SESSION,
    readonly.ENV_CHAT: str(CHAT),
    readonly.ENV_TOKEN: TOKEN,
}
READ = f"/read?chat={CHAT}"
MESSAGE = types.Message(id=5000, peer_id=types.PeerChannel(1234), date=DATE, message="synthetic")
PAGE = types.messages.Messages(messages=[MESSAGE], chats=[], users=[], topics=[])
UNAUTHORIZED = (401, {"error": "unauthorized"})
NOT_A_READ_OF_THE_APPROVED_CHAT = (
    403, {"error": "only the approved chat is read, and nothing else is asked for"})
UNKNOWN_OPERATION = (404, {"error": "unknown operation"})
READ_FAILED = (503, {"error": "read failed"})


def _ask(port, method, target, token=TOKEN, body=None):
    """``(status, body)`` of one request to the interface on ``port``: a
    refusal is an answer like any other, and a ``HEAD`` gets no body."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request(
        method, target, body=None if body is None else json.dumps(body),
        headers={} if token is None else {"Authorization": "Bearer " + token})
    response = connection.getresponse()
    text = response.read()
    connection.close()
    try:
        return response.status, json.loads(text) if text else None
    except ValueError:
        return response.status, text  # not the interface's JSON: whatever came


def _raw(port, method, target, token=TOKEN):
    """``(status line, body)`` of the bytes the interface answers to a request
    sent as it is: what a client, which reads no body for a `HEAD`, would
    miss."""
    request = f"{method} {target} HTTP/1.0\r\nAuthorization: Bearer {token}\r\n\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        connection.sendall(request.encode())
        answer = b""
        chunk = connection.recv(4096)
        while chunk:
            answer += chunk
            chunk = connection.recv(4096)
    head, _, body = answer.partition(b"\r\n\r\n")
    return head.split(b"\r\n")[0], body


def _server_seen():
    """A stand-in for ``HTTPServer`` that listens nowhere, and the list it
    keeps in what the service asked of it."""
    seen = []

    class Server:
        def __init__(self, address, handler):
            seen.append((address, handler.keywords))

        def serve_forever(self):
            seen.append("serving")

    return seen, Server


def _patterns(name):
    """The patterns of an ignore file: no comments, no blank lines, no
    trailing slash."""
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    return {
        line.strip().rstrip("/") for line in lines if line.strip() and not line.startswith("#")}


@pytest.fixture
def not_signed_in(transport, monkeypatch):
    """The ``transport`` fixture, with every client it makes saying that its
    session is not signed in, as the service's session is until the owner
    signs it in. The service must leave it as it is: one that went on to sign
    it in would stop at the terminal check of the CLI's own login step,
    ``_authorize_client`` in ``runtime.py``, far from Telegram's own refusal.
    """
    make_client = runtime.TelegramClient

    async def is_user_authorized():
        return False

    def make(session, api_id, api_hash, **options):
        client = make_client(session, api_id, api_hash, **options)
        client.is_user_authorized = is_user_authorized
        return client

    monkeypatch.setattr(runtime, "TelegramClient", make)
    monkeypatch.setattr(runtime.sys.stdin, "isatty", lambda: False)
    return transport


@pytest.fixture
def interface(not_signed_in, monkeypatch):
    """The interface on a free port of this host, served in a thread of its
    own: ``(port, transport)``."""
    for name, value in ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    server = readonly.serve(("127.0.0.1", 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1], not_signed_in
    server.shutdown()
    server.server_close()


@pytest.fixture
def own_umask():
    """Gives the process its own umask back after a test that runs
    ``main()``, which sets one."""
    before = os.umask(0)
    os.umask(before)
    yield
    os.umask(before)


def test_the_service_does_not_start_half_configured(monkeypatch):
    monkeypatch.setenv(readonly.ENV_CHAT, str(CHAT))
    monkeypatch.delenv(readonly.ENV_TOKEN, raising=False)
    # Without a token anyone could read.
    with pytest.raises(CLIError):
        readonly.serve(("127.0.0.1", 0))
    monkeypatch.setenv(readonly.ENV_TOKEN, TOKEN)
    # Without an id no chat can be told from an approved one.
    monkeypatch.setenv(readonly.ENV_CHAT, "not-an-id")
    with pytest.raises(CLIError):
        readonly.serve(("127.0.0.1", 0))
    monkeypatch.setenv(readonly.ENV_CHAT, str(CHAT))
    readonly.serve(("127.0.0.1", 0)).server_close()


def test_one_read_of_the_approved_chat_and_nothing_else_reaches_telegram(
        interface, monkeypatch, capsys):
    port, transport = interface
    transport.input_peers = {CHAT: CHAT_PEER}
    transport.answers = [PAGE]

    # Each refused before a client exists, so before Telegram.
    assert _ask(port, "GET", READ, token=None) == UNAUTHORIZED
    assert _ask(port, "GET", READ, token="not-the-token") == UNAUTHORIZED
    assert _ask(port, "GET", f"/read?chat={CHAT + 1}") == NOT_A_READ_OF_THE_APPROVED_CHAT
    assert _ask(port, "GET", "/read?chat=me") == NOT_A_READ_OF_THE_APPROVED_CHAT
    assert _ask(port, "GET", "/read") == NOT_A_READ_OF_THE_APPROVED_CHAT
    assert _ask(port, "GET", READ + "&limit=100") == NOT_A_READ_OF_THE_APPROVED_CHAT
    # The operation lives at one path: another one is unknown, whoever it asks for.
    assert _ask(port, "GET", "/elsewhere" + READ) == UNKNOWN_OPERATION
    assert _ask(
        port, "POST", "/send", body={"chat": CHAT, "text": "synthetic"}) == UNKNOWN_OPERATION
    assert _ask(port, "POST", "/read", body={"chat": CHAT}) == UNKNOWN_OPERATION
    # Every other method meets the same gate, and a HEAD carries no body.
    assert _ask(port, "HEAD", READ, token=None) == (401, None)
    assert _raw(port, "HEAD", READ) == (b"HTTP/1.0 404 Not Found", b"")
    assert _ask(port, "OPTIONS", READ) == UNKNOWN_OPERATION
    assert _ask(port, "TRACE", READ) == UNKNOWN_OPERATION
    assert (transport.created, transport.requests) == ([], [])

    # The session is not signed in, and the service leaves it so: the read
    # goes out as it is. The approved chat: the latest message, and nothing
    # besides it, by the CLI's own read of one request.
    assert _ask(port, "GET", READ) == (
        200, {"messages": [serialization.serialize_result(MESSAGE)]})
    (request,) = transport.requests
    assert isinstance(request, GetHistoryRequest)
    assert (request.peer, request.limit) == (CHAT_PEER, 1)
    # One client for it, its session from the environment, closed after the read.
    assert transport.created == [(SESSION, {})]
    assert transport.disconnected

    # Telegram refuses a session that is not signed in: the answer is the
    # fixed error, and the log names the refusal, wrapped by the CLI under
    # `no_auto_login`, and nothing more of it.
    transport.answers = [errors.AuthKeyUnregisteredError(request)]
    assert _ask(port, "GET", READ) == READ_FAILED
    captured = capsys.readouterr()
    assert "Read failed: CLIError caused by AuthKeyUnregisteredError" in captured.err
    # Nothing of the session, the credentials or the token is in the log.
    for secret in (SESSION, API_HASH, TOKEN):
        assert secret not in captured.out + captured.err

    # A connection that sends nothing is closed once the socket times out,
    # and the only thread is free again.
    with monkeypatch.context() as brief:
        # A twentieth of the real timeout, which has to be a number.
        brief.setattr(readonly._Handler, "timeout", readonly._Handler.timeout / 20)
        with socket.create_connection(("127.0.0.1", port), timeout=10) as parked:
            assert parked.recv(1) == b""
    assert "Request timed out" in capsys.readouterr().err
    assert _ask(port, "GET", READ, token=None) == UNAUTHORIZED


def test_a_reader_that_goes_before_the_answer_is_logged_by_name_alone(interface, capsys):
    port, transport = interface
    reading, gone = threading.Event(), threading.Event()

    def answer(request):
        reading.set()
        gone.wait(10)  # released once the reader is gone
        return PAGE

    transport.input_peers = {CHAT: CHAT_PEER}
    transport.answers = [answer]
    with socket.create_connection(("127.0.0.1", port), timeout=10) as reader:
        # A reset, not a polite close: the next write of the service fails at once.
        reader.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        reader.sendall(f"GET {READ} HTTP/1.0\r\nAuthorization: Bearer {TOKEN}\r\n\r\n".encode())
        assert reading.wait(10)
    gone.set()

    # The only thread is free again, and the log says what happened by the
    # name of the error, with no traceback and nothing of the session.
    assert _ask(port, "GET", READ, token=None) == UNAUTHORIZED
    log = capsys.readouterr().err
    assert "Traceback" not in log and "Exception occurred" not in log
    named = [
        line for line in log.splitlines() if line.endswith(("BrokenPipeError", "ConnectionResetError"))]
    assert len(named) == 1
    for secret in (SESSION, API_HASH, TOKEN):
        assert secret not in log


def test_the_docs_say_the_timeout_the_handler_has():
    """README gives it as a number and AGENTS.md by the attribute: the three
    are held together here."""
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    agents = " ".join((ROOT / "AGENTS.md").read_text(encoding="utf-8").split())
    assert f"closed after {readonly._Handler.timeout} seconds" in readme
    assert "`_Handler.timeout`" in agents


def test_the_build_takes_no_credentials_sessions_or_working_files():
    """`.dockerignore` carries every pattern of `.gitignore` (a leading `**/`
    allowed), and the session the CLI writes under a name of its own."""
    ignored = {pattern.removeprefix("**/") for pattern in _patterns(".dockerignore")}
    assert ignored >= _patterns(".gitignore")
    assert {"*.session*", ".telethon-cli", ".git"} <= ignored


@pytest.mark.parametrize("given, port", [("8080", 8080), (None, 5000)])
def test_main_serves_on_the_port_it_is_given(monkeypatch, capsys, own_umask, given, port):
    seen, server = _server_seen()
    monkeypatch.setattr(readonly, "HTTPServer", server)
    for name, value in ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    if given is None:
        monkeypatch.delenv(readonly.ENV_PORT, raising=False)
    else:
        monkeypatch.setenv(readonly.ENV_PORT, given)

    assert readonly.main() is None

    # Every interface of the port, with the chat and the token, left to serve.
    assert seen == [(("", port), {"chat": CHAT, "token": TOKEN}), "serving"]
    # The session file the read goes on to write is the service's alone.
    assert os.umask(0o077) == 0o077
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("given", ["not-a-number", "", "0", "70000", "-1"])
def test_a_port_that_is_no_port_is_refused_before_anything_listens(
        monkeypatch, capsys, own_umask, given):
    seen, server = _server_seen()
    monkeypatch.setattr(readonly, "HTTPServer", server)
    for name, value in ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(readonly.ENV_PORT, given)

    assert readonly.main() == 2

    assert seen == []
    assert "PORT must be a number" in capsys.readouterr().err
