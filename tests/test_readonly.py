"""The read-only interface, offline (issue #70).

Without network: the read is the CLI's own ``messages get-messages`` on a
real ``TelegramClient`` whose sender is the scripted ``transport`` fixture,
reached through a real HTTP request to the interface. Every id, hash and
token here is synthetic.
"""
import datetime
import http.client
import json
import socket
import threading

import pytest
from telethon import errors, types
from telethon.tl.functions.messages import GetHistoryRequest

from telethon_cli import readonly, runtime, serialization
from telethon_cli.errors import CLIError

DATE = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
CHAT = -(10**12 + 1234)  # the one approved chat, a supergroup by its id
CHAT_PEER = types.InputPeerChannel(1234, 777)
TOKEN = "synthetic-read-token"
API_HASH = "synthetic-api-hash"
SESSION = "synthetic-session"
READ = "/read?chat={}".format(CHAT)
MESSAGE = types.Message(id=5000, peer_id=types.PeerChannel(1234), date=DATE, message="synthetic")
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
    request = "{} {} HTTP/1.0\r\nAuthorization: Bearer {}\r\n\r\n".format(method, target, token)
    with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
        connection.sendall(request.encode())
        answer = b""
        chunk = connection.recv(4096)
        while chunk:
            answer += chunk
            chunk = connection.recv(4096)
    head, _, body = answer.partition(b"\r\n\r\n")
    return head.split(b"\r\n")[0], body


@pytest.fixture
def not_signed_in(transport, monkeypatch):
    """The ``transport`` fixture, with every client it makes saying that its
    session is not signed in, as the service's session is until the owner
    signs it in. The service must leave it as it is: one that went on to sign
    it in would stop at telethon's terminal check here, far from Telegram's
    own refusal."""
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


def test_one_read_of_the_approved_chat_and_nothing_else_reaches_telegram(
        not_signed_in, monkeypatch, capsys):
    transport = not_signed_in
    monkeypatch.setenv("TG_API_ID", "100")
    monkeypatch.setenv("TG_API_HASH", API_HASH)
    monkeypatch.setenv("TG_SESSION", SESSION)
    monkeypatch.setenv(readonly.ENV_CHAT, str(CHAT))

    # It does not start half-configured: without a token anyone could read,
    # and without an id no chat can be told from an approved one.
    with pytest.raises(CLIError):
        readonly.serve(("127.0.0.1", 0))
    monkeypatch.setenv(readonly.ENV_TOKEN, TOKEN)
    monkeypatch.setenv(readonly.ENV_CHAT, "not-an-id")
    with pytest.raises(CLIError):
        readonly.serve(("127.0.0.1", 0))
    monkeypatch.setenv(readonly.ENV_CHAT, str(CHAT))

    transport.input_peers = {CHAT: CHAT_PEER}
    transport.answers = [
        types.messages.Messages(messages=[MESSAGE], chats=[], users=[], topics=[])]
    server = readonly.serve(("127.0.0.1", 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    try:
        # Each refused before a client exists, so before Telegram.
        assert _ask(port, "GET", READ, token=None) == UNAUTHORIZED
        assert _ask(port, "GET", READ, token="not-the-token") == UNAUTHORIZED
        assert _ask(port, "GET", "/read?chat={}".format(CHAT + 1)) == NOT_A_READ_OF_THE_APPROVED_CHAT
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
    finally:
        server.shutdown()
        server.server_close()
