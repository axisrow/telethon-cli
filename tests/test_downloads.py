"""The download commands on telethon's real methods and a scripted sender.

Every request is answered from local bytes, so nothing reaches Telegram. The
first test pins what telethon 1.46.0 itself does, which is what the CLI's
handling answers to: a telethon that mends it turns the test red.
"""
import asyncio
import json

from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.tl import types
from telethon.tl.functions.upload import GetFileRequest

from conftest import _FakeTransport
from telethon_cli import app, runtime


CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
# What a `$call` under telethon.tl.types builds, which needs no developer mode.
LOCATION = json.dumps({"$call": {
    "path": "telethon.tl.types.InputFileLocation",
    "kwargs": {"volume_id": 1, "local_id": 2, "secret": 3, "file_reference": ""}}})


def _location():
    return types.InputFileLocation(volume_id=1, local_id=2, secret=3, file_reference=b"")


def _offline_client(sender):
    """A real TelegramClient on the scripted sender: telethon's own method
    bodies run, and nothing reaches the network."""
    client = TelegramClient(MemorySession(), 100, "hash")
    client._sender = sender
    return client


def _serves(data):
    """The answer to a GetFileRequest, read from ``data`` at the offset asked for."""
    def answer(request):
        return types.upload.File(
            type=types.storage.FileUnknown(), mtime=0,
            bytes=data[request.offset:request.offset + request.limit])

    return answer


def _script(transport, data):
    transport.answers = [_serves(data)] * 8


def _run(monkeypatch, capsys, *arguments):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([*arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


def _hexes(captured):
    """The chunks of one iter-download output, as hex."""
    assert "memory at" not in captured.out
    return [chunk["hex"] for chunk in json.loads(captured.out)]


# --- what telethon 1.46.0 itself does ----------------------------------------


def test_telethon_yields_memoryviews_outside_its_direct_branch():
    async def chunks(**kwargs):
        transport = _FakeTransport()
        _script(transport, b"ABCDE")
        return [chunk async for chunk in _offline_client(transport).iter_download(_location(), **kwargs)]

    assert [type(chunk) for chunk in asyncio.run(chunks())] == [bytes]
    assert [type(chunk) for chunk in asyncio.run(chunks(chunk_size=2))] == [memoryview] * 3


# --- issue #44: every chunk comes back as its bytes --------------------------


def test_iter_download_gives_the_bytes_whatever_branch_telethon_takes(monkeypatch, transport, capsys):
    _script(transport, b"ABCD")

    code, captured = _run(monkeypatch, capsys, "downloads", "iter-download", "--file", LOCATION)
    assert (code, captured.err) == (0, "")
    assert _hexes(captured) == ["41424344"]

    _code, captured = _run(
        monkeypatch, capsys, "downloads", "iter-download", "--file", LOCATION, "--chunk-size", "2")
    assert _hexes(captured) == ["4142", "4344"]

    _code, captured = _run(
        monkeypatch, capsys, "downloads", "iter-download", "--file", LOCATION, "--offset", "1")
    assert _hexes(captured) == ["424344"]

    assert len(transport.requests) == 3
    assert all(isinstance(request, GetFileRequest) for request in transport.requests)


def test_iter_download_keeps_the_order_and_the_edges_of_the_chunks(monkeypatch, transport, capsys):
    """More data than one request brings, in chunks that do not fill a request, the last short."""
    data = bytes(range(256)) * 32 + b"xyz"
    _script(transport, data)

    code, captured = _run(
        monkeypatch, capsys, "downloads", "iter-download", "--file", LOCATION,
        "--chunk-size", "1000", "--request-size", "4096")

    assert (code, captured.err) == (0, "")
    chunks = [bytes.fromhex(hex_) for hex_ in _hexes(captured)]
    assert [len(chunk) for chunk in chunks] == [1000] * 8 + [195]
    assert b"".join(chunks) == data
    assert len(transport.requests) >= 3
    assert all(isinstance(request, GetFileRequest) for request in transport.requests)
