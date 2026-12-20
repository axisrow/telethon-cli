"""The read-only interface, offline (issue #70).

Without network: the read is the CLI's own ``messages get-messages`` on a
real ``TelegramClient`` whose sender is the scripted ``transport`` fixture,
reached through a real HTTP request to the interface. Every id, hash and
token here is synthetic.
"""
import datetime
import http.client
import json
import threading

import pytest
from telethon import errors, types
from telethon.tl.functions.messages import GetHistoryRequest

from telethon_cli import readonly, serialization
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


def _ask(port, method, target, token=TOKEN, body=None):
    """``(status, body)`` of one request to the interface on ``port``: a
    refusal is an answer like any other."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request(
        method, target, body=None if body is None else json.dumps(body),
        headers={} if token is None else {"Authorization": "Bearer " + token})
    response = connection.getresponse()
    answer = response.status, json.loads(response.read())
    connection.close()
    return answer


def test_one_read_of_the_approved_chat_and_nothing_else_reaches_telegram(
        transport, monkeypatch, capsys):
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
        assert (transport.created, transport.requests) == ([], [])

        # The approved chat: the latest message, and nothing besides it, by the
        # CLI's own read of one request.
        assert _ask(port, "GET", READ) == (
            200, {"messages": [serialization.serialize_result(MESSAGE)]})
        (request,) = transport.requests
        assert isinstance(request, GetHistoryRequest)
        assert (request.peer, request.limit) == (CHAT_PEER, 1)
        # One client for it, its session from the environment, closed after the read.
        assert transport.created == [(SESSION, {})]
        assert transport.disconnected

        # Telegram refuses, here a session that is not signed in: the answer is
        # the fixed error, and the name of the refusal is all the log says.
        transport.answers = [errors.AuthKeyUnregisteredError(request)]
        assert _ask(port, "GET", READ) == (503, {"error": "read failed"})
        captured = capsys.readouterr()
        assert "AuthKeyUnregisteredError" in captured.err
        # Nothing of the session, the credentials or the token is in the log.
        for secret in (SESSION, API_HASH, TOKEN):
            assert secret not in captured.out + captured.err
    finally:
        server.shutdown()
        server.server_close()
