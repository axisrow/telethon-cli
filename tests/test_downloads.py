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
# A file location without a file reference, a profile photo's: the one kind a
# `$call` under telethon.tl.types builds whole, so it needs no developer mode.
LOCATION = json.dumps({"$call": {
    "path": "telethon.tl.types.InputPeerPhotoFileLocation",
    "kwargs": {"peer": {"$call": {"path": "telethon.tl.types.InputPeerUser", "args": [1, 2]}},
               "photo_id": 3, "big": True}}})
# A file reference is bytes, which a `$call` carries in developer mode only.
FROM_HEX = {"$call": {"path": "builtins.bytes.fromhex", "args": ["00ff"]}}


def _call(name, *args, **kwargs):
    """A `$call` of a constructor of telethon.tl.types."""
    spec = {"path": "telethon.tl.types." + name}
    if args:
        spec["args"] = list(args)
    if kwargs:
        spec["kwargs"] = kwargs
    return {"$call": spec}


def _document(reference):
    """A document whose file reference is ``reference``. It is of no other data
    center: the scripted sender stands for this one."""
    return _call("Document", id=5, access_hash=6, file_reference=reference,
                 date="2026-01-01 00:00:00+00:00", mime_type="application/pdf",
                 size=4, dc_id=None, attributes=[])


def _document_location(reference):
    return json.dumps(_call("InputDocumentFileLocation", id=5, access_hash=6,
                            file_reference=reference, thumb_size=""))


def _media(reference):
    return json.dumps(_call("MessageMediaDocument", document=_document(reference)))


MEDIA = _media(FROM_HEX)


def _photo(reference, **extra):
    """A photo whose file reference is ``reference``, with one still size
    unless ``extra`` brings its own ``sizes``."""
    if "sizes" not in extra:
        extra["sizes"] = [_call("PhotoSize", type="x", w=1, h=1, size=4)]
    return _call("Photo", id=5, access_hash=6, file_reference=reference, date="2026-01-01 00:00:00+00:00",
                 dc_id=None, **extra)


def _web_page(**media):
    """A web page carrying a ``document`` or a ``photo``; with neither there is
    nothing to download from it."""
    return _call("MessageMediaWebPage", webpage=_call(
        "WebPage", id=1, url="https://example.org", display_url="example.org", hash=2, **media))


def _message(media):
    """A message whose media is ``media``."""
    return _call("Message", id=42, peer_id=_call("PeerUser", 7), media=media)


def _service_message(action, **extra):
    """A service message of ``action``. `download_media` reads a file from one
    only when a group's picture changed, and through its ``photo`` property."""
    return _call("MessageService", id=42, peer_id=_call("PeerChannel", 3), action=action, **extra)


def _location():
    return types.InputPeerPhotoFileLocation(peer=types.InputPeerUser(1, 2), photo_id=3, big=True)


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


def _developer_mode(project_root):
    (project_root / ".telethon-cli.json").write_text('{"developer_mode": true}', encoding="utf-8")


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


def test_telethon_sends_a_file_reference_of_any_kind_after_opening_the_output(tmp_path):
    """Why the CLI checks the reference before a client exists: telethon does not."""
    for reference in ("", None, 5):
        target = tmp_path / "out.bin"
        target.write_bytes(b"kept")
        transport = _FakeTransport()
        transport.answers = [OSError("the connection was lost")]
        location = types.InputDocumentFileLocation(
            id=5, access_hash=6, file_reference=reference, thumb_size="")

        async def download():
            await _offline_client(transport).download_file(location, str(target))

        with pytest.raises(OSError):
            asyncio.run(download())

        (request,) = transport.requests
        assert request.location.file_reference == reference
        assert target.read_bytes() == b""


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
    assert "builtins.bytes.fromhex" in download_file
    assert "so that form needs developer mode" in download_file
    assert "--file FILE the output path" in download_file
    assert "omitted, the bytes are returned" in download_file

    iter_download = _help(capsys, "downloads", "iter-download")
    assert "--file FILE the file location" in iter_download

    download_media = _help(capsys, "downloads", "download-media")
    assert "--message MESSAGE the media to download" in download_media
    assert "a Bot API file id, which needs no developer mode" in download_media
    assert "telethon.tl.types.MessageMediaDocument" in download_media
    assert "builtins.bytes.fromhex" in download_media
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
    assert "developer mode" in captured.err


# Every way to give a file reference that is not bytes: the reference itself,
# then where it is given. A `$call` takes JSON, so text, `null` and a number
# are what a location built without developer mode carries.
_NOT_BYTES = [
    (reference, ("downloads", "download-file", "--input-location", _document_location(reference),
                 "--file", "out.bin"))
    for reference in ("", None, 5, "00ff")
] + [
    ("", ("downloads", "iter-download", "--file", _document_location(""))),
    ("", ("downloads", "download-file", "--kwargs-json", json.dumps({
        "input_location": _call("InputDocumentFileLocation", id=5, access_hash=6,
                                file_reference="", thumb_size=""),
        "file": "out.bin"}))),
    ("", ("downloads", "download-file", "--args-json", json.dumps([
        _call("InputDocumentFileLocation", id=5, access_hash=6, file_reference="", thumb_size="")]),
        "--file", "out.bin")),
    ("", ("downloads", "download-media", "--message", _media(""), "--file", "out.bin")),
    (None, ("downloads", "download-media", "--message", _media(None), "--file", "out.bin")),
    ("", ("downloads", "download-media", "--kwargs-json", json.dumps({
        "message": _call("MessageMediaDocument", document=_document(""))}))),
    ("", ("downloads", "download-media", "--message", json.dumps(_message(_call(
        "MessageMediaDocument", document=_document("")))), "--file", "out.bin")),
    # The document or photo under what `download_media` unwraps: a message (a
    # service message too) and a web page, one inside the other as well. Issue
    # #45: the web page inside the message was not unwrapped, and its reference
    # went out unchecked. The document or photo itself too.
    ("", ("downloads", "download-media", "--message", json.dumps(_document("")), "--file", "out.bin")),
    (None, ("downloads", "download-media", "--message", json.dumps(_photo(None)), "--file", "out.bin")),
    ("", ("downloads", "download-media", "--message", json.dumps(_web_page(document=_document(""))), "--file", "out.bin")),
    ("", ("downloads", "download-media", "--message", json.dumps(_web_page(photo=_photo(""))), "--file", "out.bin")),
    ("", ("downloads", "download-media", "--message", json.dumps(_call(
        "MessageMediaPhoto", photo=_photo(""))), "--file", "out.bin")),
    ("", ("downloads", "download-media", "--message",
          json.dumps(_message(_web_page(document=_document("")))), "--file", "out.bin")),
    ("00ff", ("downloads", "download-media", "--message",
              json.dumps(_message(_web_page(photo=_photo("00ff")))), "--file", "out.bin")),
    ("", ("downloads", "download-media", "--kwargs-json", json.dumps({
        "message": _message(_web_page(document=_document(""))), "file": "out.bin"}))),
    ("", ("downloads", "download-media", "--message", json.dumps(_service_message(
        _call("MessageActionChatEditPhoto", photo=_photo("")))), "--file", "out.bin")),
    (5, ("downloads", "download-media", "--args-json", json.dumps([
        _service_message(_call("MessageActionChatEditPhoto", photo=_photo(5))), "out.bin"]))),
    # A photo with a video size and no still one: `download_media` builds its
    # location itself, where `utils._get_file_info` cannot.
    ("", ("downloads", "download-media", "--message", json.dumps(_call(
        "MessageMediaPhoto", photo=_photo("", sizes=[], video_sizes=[
            _call("VideoSize", type="u", w=1, h=1, size=4)]))), "--file", "out.bin")),
]


@pytest.mark.parametrize("reference, arguments", _NOT_BYTES)
def test_a_file_reference_that_is_not_bytes_is_refused_before_any_client_or_output_file(
        monkeypatch, transport, capsys, reference, arguments):
    target = Path.cwd() / "out.bin"
    target.write_bytes(b"kept")

    code, captured = _run(monkeypatch, capsys, *arguments)

    assert (code, captured.out) == (2, "")
    assert transport.created == []
    assert transport.requests == []
    assert target.read_bytes() == b"kept"
    assert "a file reference is bytes, not {!r}".format(reference) in captured.err
    assert "builtins.bytes.fromhex" in captured.err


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


# --- the working forms --------------------------------------------------------


def test_a_location_without_a_file_reference_needs_no_developer_mode(monkeypatch, transport, capsys):
    _script(transport, b"ABCD")

    # Without an output path, the bytes are the answer.
    code, captured = _run(monkeypatch, capsys, "downloads", "download-file", "--input-location", LOCATION)
    assert (code, captured.err, json.loads(captured.out)) == (0, "", BYTES_A_B_C_D)

    code, captured = _run(
        monkeypatch, capsys, "downloads", "download-file", "--input-location", LOCATION, "--file", "out.bin")
    assert (code, captured.err, json.loads(captured.out)) == (0, "", None)
    assert (Path.cwd() / "out.bin").read_bytes() == b"ABCD"


def test_the_media_is_given_as_a_call_in_developer_mode_and_its_reference_reaches_the_request(
        monkeypatch, project_root, transport, capsys):
    _developer_mode(project_root)
    _script(transport, b"ABCD")

    code, captured = _run(
        monkeypatch, capsys, "downloads", "download-media", "--message", MEDIA, "--file", "media.bin")
    assert (code, captured.err, json.loads(captured.out)) == (0, "", "media.bin")
    assert (Path.cwd() / "media.bin").read_bytes() == b"ABCD"
    (request,) = transport.requests
    assert request.location.file_reference == b"\x00\xff"

    # Without an output path, the media is saved in the current directory under its own name.
    code, captured = _run(monkeypatch, capsys, "downloads", "download-media", "--message", MEDIA)
    saved = Path(json.loads(captured.out))
    assert (code, captured.err) == (0, "")
    assert saved.name.startswith("document_") and saved.suffix == ".pdf"
    assert saved.read_bytes() == b"ABCD"


def test_a_web_page_downloads_with_a_reference_that_is_bytes_and_one_without_media_answers_none(
        monkeypatch, project_root, transport, capsys):
    """The shapes the reference is read through (issue #45): a document or a
    photo of a web page, under a message, or the photo a service message
    changed a group's picture to, still downloads; a web page with no document
    and no photo, or whose page was not fetched, answers what it did,
    telethon's ``None`` with no request."""
    _developer_mode(project_root)
    _script(transport, b"ABCD")

    for media in (_web_page(document=_document(FROM_HEX)), _web_page(photo=_photo(FROM_HEX)),
                  _message(_web_page(document=_document(FROM_HEX))),
                  _service_message(_call("MessageActionChatEditPhoto", photo=_photo(FROM_HEX))),
                  # The photo of a photo media comes before the one of the action.
                  _service_message(_call("MessageActionChatEditPhoto", photo=_photo("")),
                                   media=_call("MessageMediaPhoto", photo=_photo(FROM_HEX)))):
        code, captured = _run(
            monkeypatch, capsys, "downloads", "download-media",
            "--message", json.dumps(media), "--file", "page.bin")
        assert (code, captured.err, json.loads(captured.out)) == (0, "", "page.bin")
        assert (Path.cwd() / "page.bin").read_bytes() == b"ABCD"

    assert len(transport.requests) == 5
    assert all(isinstance(request, GetFileRequest) for request in transport.requests)
    assert all(request.location.file_reference == b"\x00\xff" for request in transport.requests)

    for media in (_web_page(), _call("MessageMediaWebPage", webpage=_call("WebPageEmpty", id=1)),
                  _message(_web_page()),
                  # Another action is no download, whatever media it is given.
                  _service_message(_call("MessageActionPinMessage"),
                                   media=_call("MessageMediaPhoto", photo=_photo("")))):
        code, captured = _run(monkeypatch, capsys, "downloads", "download-media", "--message", json.dumps(media))
        assert (code, captured.err, json.loads(captured.out)) == (0, "", None)

    assert len(transport.requests) == 5


def test_a_bot_api_file_id_is_the_other_way_to_name_the_media(monkeypatch, transport, capsys):
    """Without developer mode. Telethon resolves the id to a document whose file
    reference is empty bytes, which is left to it."""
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
    _developer_mode(project_root)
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
    location = _document_location(FROM_HEX)

    code, captured = _run(monkeypatch, capsys, "downloads", "download-file", "--input-location", location)
    assert (code, captured.out) == (2, "")
    assert transport.created == []
    assert "developer mode" in captured.err

    _developer_mode(project_root)
    code, captured = _run(monkeypatch, capsys, "downloads", "download-file", "--input-location", location)
    assert (code, captured.err, json.loads(captured.out)) == (0, "", BYTES_A_B_C_D)
    (request,) = transport.requests
    assert request.location.file_reference == b"\x00\xff"
