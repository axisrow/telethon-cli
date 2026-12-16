"""What the send guards still left out (issue #29, the rest).

PR #60 and PR #63 refuse the flags telethon drops for a text message, for a
file uploaded in this call and its album, and for a Message that carries
media. Three calls still went out with exit code 0 and the flag ignored:

- a file that is not uploaded in this call: an http URL, a Bot API file id or
  a media object that is already on Telegram goes into the request as it is,
  so `--voice-note`, `--supports-streaming`, `--attributes` and the other
  options of an upload go nowhere;
- an album in which nothing is uploaded (`--supports-streaming`), or one of
  files that are already on Telegram (`--force-document`);
- a Message object as the message: it brings its own text and entities, so
  `--parse-mode` and `--formatting-entities` never reach it, nor does
  `--link-preview false` when it carries a web page.

Two layers, both offline. First what telethon 1.46.0 itself does, on the real
methods and a scripted sender, read off the request: every row of
`runtime._DROPPED_FLAGS` is true on the installed telethon, and a build that
forwards a field turns its row red. Then the CLI, which refuses before a client
exists and names the flags.
"""
import asyncio
import datetime
import io
import json

import pytest
import telethon.utils
from telethon.tl import types
from telethon.tl.functions.messages import (
    SendMediaRequest,
    SendMessageRequest,
    SendMultiMediaRequest,
    UploadMediaRequest,
)

from telethon_cli import app, registry, runtime


DATE = datetime.datetime(2026, 1, 1)
URL = "https://example.org/a.mp3"
VIDEO_URL = "https://example.org/v.mp4"
IMAGE_URL = "https://example.org/p.jpg"
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
COMMANDS = {command.name: command for command in registry.discover_public_commands()}


def _sent():
    """An Updates answer that maps to no message: enough for one dispatch."""
    return types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)


def _fetched():
    """What Telegram answers when it has fetched a file from a URL."""
    return types.MessageMediaDocument(document=types.Document(
        id=9, access_hash=10, file_reference=b"", date=DATE, mime_type="video/mp4",
        size=1, dc_id=None, attributes=[]))


def _input_document():
    return types.InputDocument(5, 6, b"")


def _call(value):
    return json.dumps(value)


INPUT_DOCUMENT = {"$call": {"path": "telethon.tl.types.InputDocument",
                            "kwargs": {"id": 5, "access_hash": 6, "file_reference": ""}}}
ATTRIBUTE = {"$call": {"path": "telethon.tl.types.DocumentAttributeFilename",
                       "kwargs": {"file_name": "as.txt"}}}
BOLD = [{"$call": {"path": "telethon.tl.types.MessageEntityBold", "kwargs": {"offset": 0, "length": 2}}}]
WEBPAGE = {"$call": {"path": "telethon.tl.types.MessageMediaWebPage",
                     "kwargs": {"webpage": {"$call": {"path": "telethon.tl.types.WebPageEmpty", "args": [5]}}}}}


def _message_object(**fields):
    """A Message as a flag can carry it: built by `$call`."""
    return {"$call": {"path": "telethon.tl.types.Message", "kwargs": dict({
        "id": 1, "date": 1767225600, "message": "hi",
        "peer_id": {"$call": {"path": "telethon.tl.types.PeerUser", "args": [1]}},
    }, **fields)}}


@pytest.fixture
def offline(transport, monkeypatch):
    """The scripted sender; the gate the real client gets is not under test."""
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    return transport


def _client(offline):
    """A real client of the scripted sender, for telethon's own methods."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    return runtime.TelegramClient("qa", 100, "hash")


def _run(capsys, method, *arguments):
    """The command of telethon's ``method`` on the scripted sender:
    (exit code, its output and error text)."""
    command = COMMANDS[method]
    code = app.main([command.group, command.cli_name, *arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


def _refused(offline, capsys, method, parameter, value, flags, refused):
    code, captured = _run(capsys, method, "--entity", "me", parameter, value, *flags)

    assert (code, captured.out) == (2, ""), captured.err
    assert all(flag in captured.err for flag in refused), captured.err
    assert (offline.created, offline.requests) == ([], [])


# --- how send_file reads a file --------------------------------------------------


def test_a_file_is_read_as_the_file_to_media_of_telethon_reads_it(tmp_path):
    """``upload`` (from this machine), ``url`` (Telegram fetches it) or
    ``existing`` (a Bot API file id, or a media object already on Telegram)."""
    path = tmp_path / "a.mp3"
    path.write_bytes(b"x")
    file_id = telethon.utils.pack_bot_file_id(types.Document(
        id=5, access_hash=6, file_reference=b"", date=DATE, mime_type="video/mp4",
        size=1, dc_id=2, attributes=[]))

    assert runtime._file_kind(b"bytes") == "upload"
    assert runtime._file_kind(io.BytesIO(b"x")) == "upload"
    assert runtime._file_kind(str(path)) == "upload"
    assert runtime._file_kind(URL) == "url"
    assert runtime._file_kind(file_id) == "existing"
    assert runtime._file_kind(_input_document()) == "existing"
    assert runtime._file_kind(types.InputMediaDice(emoticon="🎲")) == "existing"


def test_a_name_that_is_no_file_at_all_is_left_to_telethon(tmp_path):
    """Nothing is sent either way: telethon refuses it itself. The guard must
    not blame a Bot API file id for it."""
    assert runtime._file_kind(str(tmp_path / "missing.mp3")) == "upload"


# --- what telethon 1.46.0 itself does --------------------------------------------


@pytest.mark.parametrize("file, media", [
    (URL, "InputMediaDocumentExternal"), (_input_document(), "InputMediaDocument"),
], ids=["http-url", "existing-media"])
def test_a_file_that_is_not_uploaded_takes_no_option_of_an_upload(offline, file, media):
    """It goes into the request as it is: one request, so the thumb is not
    uploaded, and the progress callback is never called."""
    client = _client(offline)
    offline.answers = [_sent()]
    called = []

    def progress(sent, total):
        called.append(sent)

    asyncio.run(client.send_file(
        "me", file, mime_type="audio/mpeg", file_size=5, attributes=[
            types.DocumentAttributeFilename(file_name="as.txt")], thumb="thumb.jpg",
        voice_note=True, video_note=True, supports_streaming=True, nosound_video=True,
        progress_callback=progress, force_document=True))

    (request,) = offline.requests
    assert isinstance(request, SendMediaRequest)
    assert type(request.media).__name__ == media
    assert called == []


def test_an_image_url_still_takes_force_document(offline):
    client = _client(offline)
    offline.answers = [_sent(), _sent()]

    asyncio.run(client.send_file("me", IMAGE_URL))
    asyncio.run(client.send_file("me", IMAGE_URL, force_document=True))

    assert [type(request.media).__name__ for request in offline.requests] == [
        "InputMediaPhotoExternal", "InputMediaDocumentExternal"]


def test_an_album_of_urls_calls_no_progress(offline):
    """Telegram fetches each file (one upload request per URL), then the album
    goes out: nothing was uploaded here, so there is no progress to report and
    nothing to mark as streamable."""
    client = _client(offline)
    offline.answers = [_fetched(), _fetched(), _sent()]
    called = []

    def progress(sent, total):
        called.append(sent)

    asyncio.run(client.send_file(
        "me", [VIDEO_URL, VIDEO_URL], supports_streaming=True, progress_callback=progress))

    first, second, request = offline.requests
    assert all(isinstance(ask, UploadMediaRequest) for ask in (first, second))
    assert isinstance(request, SendMultiMediaRequest)
    assert [type(item.media) for item in request.multi_media] == [types.InputMediaDocument] * 2
    assert called == []


def test_an_album_of_existing_media_takes_no_force_document(offline):
    client = _client(offline)
    offline.answers = [_sent()]

    asyncio.run(client.send_file(
        "me", [_input_document(), types.InputPhoto(7, 8, b"")],
        force_document=True, supports_streaming=True))

    (request,) = offline.requests
    assert isinstance(request, SendMultiMediaRequest)
    assert [type(item.media).__name__ for item in request.multi_media] == [
        "InputMediaDocument", "InputMediaPhoto"]


def test_send_message_hands_a_url_to_send_file_as_it_is(offline):
    client = _client(offline)
    offline.answers = [_sent()]

    asyncio.run(client.send_message(
        "me", "x", file=VIDEO_URL, attributes=[types.DocumentAttributeFilename(file_name="as.txt")],
        thumb="thumb.jpg", supports_streaming=True, nosound_video=True))

    (request,) = offline.requests
    assert isinstance(request, SendMediaRequest)
    assert type(request.media).__name__ == "InputMediaDocumentExternal"


def test_send_message_hands_an_album_of_urls_to_send_file_as_it_is(offline):
    client = _client(offline)
    offline.answers = [_fetched(), _fetched(), _sent()]

    asyncio.run(client.send_message("me", "x", file=[VIDEO_URL, VIDEO_URL], supports_streaming=True))

    (request,) = offline.requests[2:]
    assert isinstance(request, SendMultiMediaRequest)
    assert [type(item.media) for item in request.multi_media] == [types.InputMediaDocument] * 2


def test_a_message_object_brings_its_own_text_entities_and_preview(offline):
    """Its text is sent as it is, with its own entities; a web page it carries
    is previewed whatever link_preview says."""
    client = _client(offline)
    offline.answers = [_sent(), _sent()]
    fields = dict(id=1, peer_id=types.PeerUser(user_id=1), date=DATE)
    text = types.Message(message="<b>hi</b>", **fields)

    asyncio.run(client.send_message(
        "me", text, parse_mode="html",
        formatting_entities=[types.MessageEntityBold(offset=0, length=2)]))
    asyncio.run(client.send_message(
        "me", types.Message(message="hi", media=types.MessageMediaWebPage(
            webpage=types.WebPageEmpty(id=5)), **fields),
        link_preview=False))

    markup, preview = offline.requests
    # The markup is sent as written and the entities are the object's own (none).
    assert (markup.message, markup.entities) == (text.message, text.entities)
    assert markup.entities != [types.MessageEntityBold(offset=0, length=2)]
    assert isinstance(preview, SendMessageRequest)
    assert preview.no_webpage is False


# --- the CLI refuses before a client exists ---------------------------------------


REFUSED = pytest.mark.parametrize("method, file, flags, refused", [
    ("send_file", URL, ("--voice-note", "true"), ("--voice-note",)),
    ("send_file", URL, ("--supports-streaming", "true"), ("--supports-streaming",)),
    ("send_file", URL, ("--thumb", "thumb.jpg"), ("--thumb",)),
    ("send_file", _call(INPUT_DOCUMENT), ("--force-document", "true"), ("--force-document",)),
    ("send_file", _call([VIDEO_URL, VIDEO_URL]),
     ("--supports-streaming", "true"), ("--supports-streaming",)),
    ("send_file", _call([INPUT_DOCUMENT, INPUT_DOCUMENT]),
     ("--force-document", "true"), ("--force-document",)),
    ("send_message", URL, ("--supports-streaming", "true", "--attributes", _call(ATTRIBUTE)),
     ("--supports-streaming", "--attributes")),
    ("send_message", _call([VIDEO_URL, VIDEO_URL]),
     ("--supports-streaming", "true"), ("--supports-streaming",)),
    ("send_message", _call([INPUT_DOCUMENT, INPUT_DOCUMENT]),
     ("--force-document", "true"), ("--force-document",)),
], ids=["url-voice-note", "url-streaming", "url-thumb", "existing-force-document",
        "album-of-urls", "album-of-existing", "message-with-url", "message-album-of-urls",
        "message-album-of-existing"])


@REFUSED
def test_flags_a_file_that_is_not_uploaded_drops_are_refused(offline, capsys, method, file, flags, refused):
    offline.answers = [_sent()]

    _refused(offline, capsys, method, "--file", file, flags, refused)


@pytest.mark.parametrize("form", ["flag", "positional", "kwargs-json"])
def test_a_url_file_is_refused_however_it_is_given(offline, capsys, form):
    arguments = {
        "flag": ("--entity", "me", "--file", URL),
        "positional": ("--args-json", _call(["me", URL])),
        "kwargs-json": ("--kwargs-json", _call({"entity": "me", "file": URL})),
    }[form]

    code, captured = _run(capsys, "send_file", *arguments, "--voice-note", "true")

    assert (code, captured.out) == (2, "")
    assert "--voice-note" in captured.err
    assert (offline.created, offline.requests) == ([], [])


@pytest.mark.parametrize("file", [URL, _call(INPUT_DOCUMENT)], ids=["url", "existing"])
def test_every_option_of_an_upload_is_refused_for_a_file_that_is_not_uploaded(offline, capsys, file):
    code, captured = _run(
        capsys, "send_file", "--entity", "me", "--file", file, "--kwargs-json", _call({
            "mime_type": "audio/mpeg", "file_size": 5, "video_note": True, "nosound_video": True}))

    assert (code, captured.out) == (2, "")
    for flag in ("--mime-type", "--file-size", "--video-note", "--nosound-video"):
        assert flag in captured.err, captured.err
    assert (offline.created, offline.requests) == ([], [])


@pytest.mark.parametrize("media, flags, refused", [
    (None, ("--parse-mode", "html"), ("--parse-mode",)),
    (None, ("--formatting-entities", _call(BOLD)), ("--formatting-entities",)),
    (WEBPAGE, ("--link-preview", "false"), ("--link-preview",)),
], ids=["parse-mode", "formatting-entities", "web-page"])
def test_flags_a_message_object_does_not_take_are_refused(offline, capsys, media, flags, refused):
    offline.answers = [_sent()]

    _refused(offline, capsys, "send_message", "--message",
             _call(_message_object(**({"media": media} if media else {}))), flags, refused)


# --- what still reaches ----------------------------------------------------------


def _uploadable(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"x")
    return str(path)


def test_an_uploaded_file_takes_the_options_of_an_upload(offline, capsys, tmp_path):
    """A single file uploaded in this call is the branch without a row: its
    options reach the request."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [True, _sent()]

    code, captured = _run(
        capsys, "send_file", "--entity", "me", "--file", _uploadable(tmp_path, "a.mp3"),
        "--voice-note", "true")

    assert (code, captured.err) == (0, ""), captured.err
    request = offline.requests[-1]
    assert isinstance(request, SendMediaRequest)
    assert type(request.media).__name__ == "InputMediaUploadedDocument"
    assert any(isinstance(attribute, types.DocumentAttributeAudio) and attribute.voice
               for attribute in request.media.attributes)


def test_an_image_url_is_not_refused_with_force_document(offline, capsys):
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    code, captured = _run(
        capsys, "send_file", "--entity", "me", "--file", IMAGE_URL, "--force-document", "true")

    assert (code, captured.err) == (0, "")
    (request,) = offline.requests
    assert type(request.media).__name__ == "InputMediaDocumentExternal"


def test_an_album_with_an_uploaded_file_still_takes_supports_streaming(offline, capsys, tmp_path):
    """An album where something is uploaded takes the option for that file."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [True, _fetched(), _fetched(), _sent()]

    code, captured = _run(
        capsys, "send_file", "--entity", "me", "--file", _call([_uploadable(tmp_path, "a.mp4"), VIDEO_URL]),
        "--supports-streaming", "true")

    assert (code, captured.err) == (0, ""), captured.err
    assert isinstance(offline.requests[-1], SendMultiMediaRequest)


def test_a_message_object_with_link_preview_false_is_not_refused(offline, capsys):
    """A Message without a web page is sent with no preview whatever: the flag
    says what the request does."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    code, captured = _run(
        capsys, "send_message", "--entity", "me", "--message", _call(_message_object()),
        "--link-preview", "false")

    assert (code, captured.err) == (0, "")
    (request,) = offline.requests
    assert isinstance(request, SendMessageRequest)
    assert request.no_webpage is True
