"""The read-only interface of the Dokku pilot (issue #70).

One operation, ``GET /read?chat=<id>``, for a caller that presents the
service's token: the latest message of the one chat the service was
configured with. Nothing else is exposed. What is refused is refused before
a client exists, so nothing reaches Telegram: a request without the token
(401), any other method or path, a send among them (404), and a request
that does not ask for the approved chat and for nothing else (403).

The read is the CLI's own ``messages get-messages --limit 1`` under
``--no-auto-login``: the client comes from ``runtime.create_client``, with
the Floodgate in front of it, and the service never signs a session in —
one that is not signed in is Telegram's to refuse. Nothing of the session
leaves it: an answer is what was read or a fixed error, and a failed read
is logged by the names of its exceptions alone (a message can quote the
session's path or a proxy's credential).

ponytail: one message per request and one request at a time (a
single-threaded server, so the session file is never shared). A connection
that sends nothing, or stops, is closed after ``_Handler.timeout`` seconds,
so it cannot park the only thread; one that keeps sending a byte at a time
can, and is for a proxy in front to hold back. A capped ``limit``, and a
gate that keeps its windows from one read to the next, are for when one
message is not enough.
"""
import argparse
import hmac
import os
import sys
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

from .errors import CLIError
from .registry import discover_public_commands
from .runtime import run_public_command
from .serialization import json_line

ENV_CHAT = "TELETHON_CLI_READ_CHAT"
ENV_TOKEN = "TELETHON_CLI_READ_TOKEN"
ENV_PORT = "PORT"
PATH = "/read"

_COMMAND = next(
    command for command in discover_public_commands()
    if command.dotted_path == "telethon.client.messages.MessageMethods.get_messages")

# No client flag: the credentials are read from the environment (TG_API_ID,
# TG_API_HASH, TG_SESSION).
_NAMESPACE = argparse.Namespace(no_auto_login=True)


def read(method, target, authorization, chat, token):
    """``(status, body)`` of one request: ``method`` and ``target`` (the path
    with its query) as they came, the ``Authorization`` header or ``None``,
    and the service's own ``chat`` and ``token``."""
    if not token or not hmac.compare_digest(
            (authorization or "").encode(), f"Bearer {token}".encode()):
        return 401, {"error": "unauthorized"}
    path, _, query = target.partition("?")
    if method != "GET" or path != PATH:
        # The one operation answers to GET: there is no other, and no send.
        return 404, {"error": "unknown operation"}
    if parse_qs(query) != {"chat": [str(chat)]}:
        return 403, {"error": "only the approved chat is read, and nothing else is asked for"}
    try:
        messages = run_public_command(_NAMESPACE, _COMMAND, [], {"entity": chat, "limit": 1})
    except Exception as exc:  # noqa: BLE001
        # Deliberately blind: whatever the read raises, the caller gets the
        # fixed error and the log names alone. A narrower catch would let a
        # message that quotes the session's path or a proxy's credential be
        # traced to stderr by the server instead.
        cause = exc.__cause__
        raised = type(cause).__name__ if cause is not None else "nothing"
        print(f"Read failed: {type(exc).__name__} caused by {raised}", file=sys.stderr)
        return 503, {"error": "read failed"}
    return 200, {"messages": messages}


class _Handler(BaseHTTPRequestHandler):
    # The server has one thread, so a connection that stops short of its
    # request cannot be left waiting: after this many idle seconds the socket
    # times out, and http.server logs it and closes the connection. What is
    # bounded is the request read and the response write, not the Telegram
    # read in between.
    timeout = 10

    def __init__(self, request, client_address, server, chat, token):
        self.chat, self.token = chat, token
        super().__init__(request, client_address, server)

    def _dispatch(self):
        status, body = read(
            self.command, self.path, self.headers.get("Authorization"), self.chat, self.token)
        payload = json_line(body).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
        except ConnectionError as exc:
            # The reader went away while the read was in flight. Said like a
            # failed read, by the name of the error alone; left alone, the
            # server would print a traceback.
            self.log_error("%s", type(exc).__name__)

    # The one operation answers to GET.
    do_GET = _dispatch

    def __getattr__(self, name):
        # Every other method meets the same gate, HEAD and OPTIONS among them:
        # left to http.server, it would answer with a 501 of its own before the
        # token is read.
        if name.startswith("do_"):
            return self._dispatch
        raise AttributeError(name)


def serve(address):
    """An ``HTTPServer`` on ``address``, configured from the environment:
    ``TELETHON_CLI_READ_CHAT`` and ``TELETHON_CLI_READ_TOKEN`` are both
    needed, and nothing listens without them."""
    chat, token = os.environ.get(ENV_CHAT), os.environ.get(ENV_TOKEN)
    if not token:
        raise CLIError(
            f"{ENV_TOKEN} is not set: the read interface does not start without it, since "
            "everyone could read the chat then.")
    try:
        chat = int(chat or "")
    except ValueError:
        raise CLIError(
            f"{ENV_CHAT} must be the id of the one approved chat, as an integer.") from None
    return HTTPServer(address, partial(_Handler, chat=chat, token=token))


def _port():
    """The port to listen on: ``PORT``, as the platform hands it over, 5000
    unless it does. Anything that is not a port is refused before anything
    listens."""
    try:
        port = int(os.environ.get(ENV_PORT, "5000"))
    except ValueError:
        port = 0
    if not 0 < port <= 65535:
        raise CLIError(f"{ENV_PORT} must be a number from 1 to 65535, the port to listen on.")
    return port


def main():
    """``python -m telethon_cli.readonly``: the interface on ``PORT``, 5000
    unless the platform hands over another. Where the service is not
    configured, nothing listens and the exit code is 2."""
    os.umask(0o077)  # the session file is the service's alone
    try:
        server = serve(("", _port()))
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
