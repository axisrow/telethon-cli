"""The download commands on telethon's real methods and a scripted sender
(issues #44 and #45).

Every request is answered from local bytes, so nothing reaches Telegram. The
first section pins what telethon 1.46.0 itself does, which is what the CLI's
handling answers to: a telethon that mends one of them turns its test red, and
the CLI's entry must go with it.
"""
import asyncio
import json
from pathlib import Path

import pytest
from telethon import TelegramClient, utils
from telethon.sessions import MemorySession
from telethon.tl import types
from telethon.tl.functions.upload import GetFileRequest

from conftest import _FakeTransport
from telethon_cli import app, runtime


CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
BYTES_A_B_C_D = {"__type__": "bytes", "hex": "41424344"}
# What a `$call` under telethon.tl.types builds, which needs no developer mode.
LOCATION = json.dumps({"$call": {
    "path": "telethon.tl.types.InputFileLocation",
    "kwargs": {"volume_id": 1, "local_id": 2, "secret": 3, "file_reference": ""}}})
# The document of no other data center: the scripted sender stands for this one.
MEDIA = json.dumps({"$call": {
    "path": "telethon.tl.types.MessageMediaDocument",
    "kwargs": {"document": {"$call": {
        "path": "telethon.tl.types.Document",
        "kwargs": {"id": 5, "access_hash": 6, "file_reference": "", "date": "2026-01-01 00:00:00+00:00",
                   "mime_type": "application/pdf", "size": 4, "dc_id": None, "attributes": []}}}}}})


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


def _help(capsys, *command):
    """The help of one command, on a single line."""
    with pytest.raises(SystemExit):
        app.build_parser().parse_args([*command, "--help"])
    return " ".join(capsys.readouterr().out.split())


# --- what telethon 1.46.0 itself does ----------------------------------------


def test_telethon_yields_memoryviews_outside_its_direct_branch():
    async def chunks(**kwargs):
        transport = _FakeTransport()
        _script(transport, b"ABCDE")
        return [chunk async for chunk in _offline_client(transport).iter_download(_location(), **kwargs)]

    assert [type(chunk) for chunk in asyncio.run(chunks())] == [bytes]
    assert [type(chunk) for chunk in asyncio.run(chunks(chunk_size=2))] == [memoryview] * 3


def test_telethon_empties_the_output_file_before_it_reads_the_location(tmp_path):
    target = tmp_path / "out.bin"
    target.write_bytes(b"kept")
    transport = _FakeTransport()

    async def download():
        await _offline_client(transport).download_file("example.txt", str(target))

    with pytest.raises(TypeError, match="Cannot cast str"):
        asyncio.run(download())

    assert (target.read_bytes(), transport.requests) == (b"", [])


def test_telethon_divides_by_a_zero_limit():
    async def first_chunk():
        return await _offline_client(_FakeTransport()).iter_download(_location(), limit=0).__anext__()

    with pytest.raises(ZeroDivisionError):
        asyncio.run(first_chunk())


def test_telethon_answers_none_for_a_message_id_without_a_request():
    async def download(message):
        transport = _FakeTransport()
        return await _offline_client(transport).download_media(message), transport.requests

    assert asyncio.run(download(42)) == (None, [])
    assert asyncio.run(download("42")) == (None, [])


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


# --- issue #45: what the flags carry ------------------------------------------


def test_help_tells_the_location_the_media_the_output_and_the_bytes_apart(capsys):
    download_file = _help(capsys, "downloads", "download-file")
    assert "--input-location INPUT_LOCATION the file location" in download_file
    assert "telethon.tl.types.InputDocumentFileLocation" in download_file
    assert "never text" in download_file
    assert "--file FILE the output path" in download_file
    assert "omitted, the bytes are returned" in download_file

    iter_download = _help(capsys, "downloads", "iter-download")
    assert "--file FILE the file location" in iter_download

    download_media = _help(capsys, "downloads", "download-media")
    assert "--message MESSAGE the media to download" in download_media
    assert "telethon.tl.types.MessageMediaDocument" in download_media
    assert "Bot API file id" in download_media
    assert "not looked up" in download_media
    assert "--file FILE the output path or directory" in download_media
    assert "saved in the current directory" in download_media

    download_profile_photo = _help(capsys, "downloads", "download-profile-photo")
    assert "--file FILE the output path or directory" in download_profile_photo
    assert "saved in the current directory" in download_profile_photo


@pytest.mark.parametrize("arguments", [
    ("downloads", "download-file", "--input-location", "example.txt", "--file", "out.bin"),
    ("downloads", "download-file", "--kwargs-json", '{"input_location": "example.txt", "file": "out.bin"}'),
    ("downloads", "download-file", "--input-location",
     '{"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}}', "--file", "out.bin"),
    ("downloads", "download-file", "--args-json",
     '[{"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}}]', "--file", "out.bin"),
    ("downloads", "iter-download", "--file", "example.txt"),
])
def test_a_location_telethon_cannot_read_is_refused_before_any_client_or_output_file(
        monkeypatch, transport, capsys, arguments):
    target = Path.cwd() / "out.bin"
    target.write_bytes(b"kept")

    code, captured = _run(monkeypatch, capsys, *arguments)

    assert (code, captured.out) == (2, "")
    assert transport.created == []
    assert transport.requests == []
    assert target.read_bytes() == b"kept"
    assert "is not a file location telethon can read" in captured.err
    assert "Cannot cast" in captured.err
    assert "$call" in captured.err
    assert "telethon.tl.types.InputDocumentFileLocation" in captured.err


@pytest.mark.parametrize("arguments", [
    ("downloads", "iter-download", "--file", LOCATION, "--limit", "0"),
    ("downloads", "iter-download", "--file", LOCATION, "--kwargs-json", '{"limit": 0}'),
])
def test_a_zero_limit_is_refused_instead_of_dividing_by_zero(
        monkeypatch, transport, capsys, arguments):
    code, captured = _run(monkeypatch, capsys, *arguments)

    assert (code, captured.out) == (2, "")
    assert transport.created == []
    assert transport.requests == []
    assert "--limit 0" in captured.err
    assert "divides by zero" in captured.err


def test_any_other_limit_still_runs(monkeypatch, transport, capsys):
    """telethon itself yields nothing for a negative limit; the CLI leaves that to it."""
    _script(transport, b"ABCD")

    code, captured = _run(
        monkeypatch, capsys, "downloads", "iter-download", "--file", LOCATION, "--limit", "-1")

    assert (code, captured.err, json.loads(captured.out)) == (0, "", [])
    assert len(transport.created) == 1


@pytest.mark.parametrize("arguments", [
    ("downloads", "download-media", "--message", "42"),
    ("downloads", "download-media", "--message", "hello"),
    ("downloads", "download-media", "--kwargs-json", '{"message": 42}'),
])
def test_download_media_does_not_take_a_message_id_for_the_media(monkeypatch, transport, capsys, arguments):
    code, captured = _run(monkeypatch, capsys, *arguments)

    assert (code, captured.out) == (2, "")
    assert transport.created == []
    assert transport.requests == []
    assert "a message id is not looked up" in captured.err
    assert "Bot API file id" in captured.err
    assert "telethon.tl.types.MessageMediaDocument" in captured.err


# --- the working forms, without developer mode ---------------------------------


def test_the_location_and_the_media_are_given_as_a_call(monkeypatch, transport, capsys):
    _script(transport, b"ABCD")

    # Without an output path, the bytes are the answer.
    code, captured = _run(monkeypatch, capsys, "downloads", "download-file", "--input-location", LOCATION)
    assert (code, captured.err, json.loads(captured.out)) == (0, "", BYTES_A_B_C_D)

    code, captured = _run(
        monkeypatch, capsys, "downloads", "download-file", "--input-location", LOCATION, "--file", "out.bin")
    assert (code, captured.err, json.loads(captured.out)) == (0, "", None)
    assert (Path.cwd() / "out.bin").read_bytes() == b"ABCD"

    code, captured = _run(
        monkeypatch, capsys, "downloads", "download-media", "--message", MEDIA, "--file", "media.bin")
    assert (code, captured.err, json.loads(captured.out)) == (0, "", "media.bin")
    assert (Path.cwd() / "media.bin").read_bytes() == b"ABCD"

    # Without an output path, the media is saved in the current directory under its own name.
    code, captured = _run(monkeypatch, capsys, "downloads", "download-media", "--message", MEDIA)
    saved = Path(json.loads(captured.out))
    assert (code, captured.err) == (0, "")
    assert saved.name.startswith("document_") and saved.suffix == ".pdf"
    assert saved.read_bytes() == b"ABCD"

    assert len(transport.requests) == 4
    assert all(isinstance(request, GetFileRequest) for request in transport.requests)


def test_a_bot_api_file_id_is_the_other_way_to_name_the_media(monkeypatch, transport, capsys):
    _script(transport, b"ABCD")
    document = types.Document(
        id=5, access_hash=6, file_reference=b"", date=None, mime_type="application/pdf",
        size=4, dc_id=2, attributes=[])

    code, captured = _run(
        monkeypatch, capsys, "downloads", "download-media",
        "--message", utils.pack_bot_file_id(document), "--file", "by-id.bin")

    assert (code, captured.err) == (0, "")
    assert (Path.cwd() / "by-id.bin").read_bytes() == b"ABCD"


def test_a_profile_photo_is_saved_under_its_name_without_an_output_path(monkeypatch, transport, capsys):
    transport.entity = types.User(
        id=7, is_self=True, access_hash=8, first_name="Ann", username="ann",
        photo=types.UserProfilePhoto(photo_id=9, dc_id=None, has_video=False))
    _script(transport, b"ABCD")

    code, captured = _run(monkeypatch, capsys, "downloads", "download-profile-photo", "--entity", "me")

    assert (code, captured.err, json.loads(captured.out)) == (0, "", "ann.jpg")
    assert (Path.cwd() / "ann.jpg").read_bytes() == b"ABCD"


def test_the_bytes_of_a_media_or_a_photo_are_asked_for_by_the_type_bytes(
        monkeypatch, project_root, transport, capsys):
    """telethon reads the type `bytes` as "into memory"; the text `bytes` is a path."""
    (project_root / ".telethon-cli.json").write_text('{"developer_mode": true}', encoding="utf-8")
    transport.entity = types.User(
        id=7, is_self=True, access_hash=8, first_name="Ann", username="ann",
        photo=types.UserProfilePhoto(photo_id=9, dc_id=None, has_video=False))
    _script(transport, b"ABCD")
    as_bytes = '{"$ref": "builtins.bytes"}'

    code, captured = _run(
        monkeypatch, capsys, "downloads", "download-media", "--message", MEDIA, "--file", as_bytes)
    assert (code, captured.err, json.loads(captured.out)) == (0, "", BYTES_A_B_C_D)

    code, captured = _run(
        monkeypatch, capsys, "downloads", "download-profile-photo", "--entity", "me", "--file", as_bytes)
    assert (code, captured.err, json.loads(captured.out)) == (0, "", BYTES_A_B_C_D)


def test_a_file_reference_reaches_the_request_only_in_developer_mode(
        monkeypatch, project_root, transport, capsys):
    """A `file_reference` is bytes, which a `$call` carries in developer mode only."""
    _script(transport, b"ABCD")
    location = json.dumps({"$call": {
        "path": "telethon.tl.types.InputDocumentFileLocation",
        "kwargs": {"id": 5, "access_hash": 6, "thumb_size": "",
                   "file_reference": {"$call": {"path": "builtins.bytes.fromhex", "args": ["00ff"]}}}}})

    code, captured = _run(monkeypatch, capsys, "downloads", "download-file", "--input-location", location)
    assert (code, captured.out) == (2, "")
    assert transport.created == []
    assert "developer mode" in captured.err

    (project_root / ".telethon-cli.json").write_text('{"developer_mode": true}', encoding="utf-8")
    code, captured = _run(monkeypatch, capsys, "downloads", "download-file", "--input-location", location)
    assert (code, captured.err, json.loads(captured.out)) == (0, "", BYTES_A_B_C_D)
    (request,) = transport.requests
    assert request.location.file_reference == b"\x00\xff"
