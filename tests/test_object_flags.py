"""Flags that carry a Telethon object: a TL family, or a filter of the method's
own family (issues #39 and #37).

Two layers, both offline. What telethon 1.46.0 itself does with a raw JSON
value, on the real methods over a scripted sender that serializes what it is
asked to send. And the CLI layer: the command refuses before a client exists,
naming the flag and a `$call` that works; each example the CLI suggests is
sent through its command, and the request serializes.
"""
import asyncio
import contextlib
import datetime
import io
import json

import pytest
from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.tl import types
from telethon.tl.functions.channels import GetParticipantsRequest
from telethon.tl.functions.messages import (
    EditMessageRequest,
    ForwardMessagesRequest,
    GetInlineBotResultsRequest,
    SearchRequest,
    SendMediaRequest,
    SendMessageRequest,
    SendMultiMediaRequest,
)

from conftest import _FakeTransport
from telethon_cli import app, runtime
from telethon_cli.serialization import CALL_EXAMPLES

DATE = datetime.datetime(2026, 1, 1)
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
BOLD = {"$call": {"path": "telethon.tl.types.MessageEntityBold", "kwargs": {"offset": 0, "length": 1}}}
ITALIC = {"$call": {"path": "telethon.tl.types.MessageEntityItalic", "kwargs": {"offset": 0, "length": 1}}}
DICE = json.dumps({"$call": {"path": "telethon.tl.types.InputMediaDice", "kwargs": {"emoticon": "x"}}})
SELF = {"me": types.InputPeerSelf()}
# The README example: one id, forwarded from Saved Messages to itself.
USER = {"me": types.InputPeerUser(1, 2)}
CHANNEL = {"me": types.InputPeerChannel(4, 5)}
FORWARD = ("messages", "forward-messages", "--entity", "me", "--messages", "9", "--from-peer", "me")


def _document(tmp_path):
    """A local file, which telethon uploads as a document that takes
    attributes. A dice is media already on Telegram and takes none: with one,
    `--attributes` is refused before a client exists (issue #29)."""
    path = tmp_path / "a.mp3"
    path.write_bytes(b"x")
    return str(path)


def _sent():
    return types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)


def _empty_page():
    return types.channels.ChannelParticipants(count=0, participants=[], chats=[], users=[])


def _serialized(transport):
    """What left the client can go on the wire."""
    return [bytes(request) for request in transport.requests]


def _run(monkeypatch, capsys, *arguments):
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    code = app.main([*arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


def _help(*command):
    """The help text of one command, its lines joined: argparse wraps a long
    hint wherever it runs out of width."""
    with contextlib.redirect_stdout(io.StringIO()) as captured, pytest.raises(SystemExit):
        app.build_parser().parse_args([*command, "--help"])
    return " ".join(captured.getvalue().split())


async def _self_peer(_entity):
    return types.InputPeerSelf()


def _offline_client(sender, peer=types.InputPeerSelf()):
    """A real TelegramClient on the scripted sender: telethon's own method
    bodies run, the TLRequest is intercepted at the client boundary, and
    nothing reaches the network."""
    client = TelegramClient(MemorySession(), 100, "hash")
    client._sender = sender

    async def resolved(_entity):
        return peer

    client.get_input_entity = resolved
    return client


# --- what telethon 1.46.0 itself does with a raw value ------------------------


def _bot_results():
    return types.messages.BotResults(query_id=1, results=[], cache_time=0, users=[])


@pytest.mark.parametrize(
    "send, answer",
    [
        (lambda client: client.inline_query("bot", "q", entity="me", geo_point={"lat": 1, "long": 1}),
         _bot_results),
        (lambda client: client.send_message("me", "x", formatting_entities=[{"offset": 0, "length": 1}]),
         _sent),
        (lambda client: client.send_message("me", "x", suggested_post=5), _sent),
    ],
    ids=["geo_point", "formatting_entities", "suggested_post"],
)
def test_telethon_puts_a_raw_value_into_the_request_and_the_wire_refuses_it(send, answer):
    transport = _FakeTransport()
    transport.answers = [answer()]

    asyncio.run(send(_offline_client(transport)))

    (request,) = transport.requests
    with pytest.raises(TypeError, match="a TLObject was expected"):
        bytes(request)


def test_telethon_sends_a_participants_request_with_a_filter_of_the_other_family():
    """Nothing in telethon stops it: the request leaves with a messages filter
    where a participants filter belongs, and it does serialize, so what
    Telegram answers to it is not something a test can see."""
    channel = types.InputPeerChannel(4, 5)
    transport = _FakeTransport()
    # Telethon asks for the total first, with its own "recent" filter.
    transport.answers = [_empty_page(), _empty_page()]

    asyncio.run(_offline_client(transport, channel).get_participants(
        channel, limit=1, filter=types.InputMessagesFilterPhotos))

    (request,) = transport.requests[1:]
    assert isinstance(request, GetParticipantsRequest)
    assert bytes(request)  # the wire takes it
    assert type(request.filter) is types.InputMessagesFilterPhotos


def test_telethon_tries_to_instantiate_a_filter_of_the_other_family():
    # `ChannelParticipantsSearch()` needs a `q`: the request is never made.
    with pytest.raises(TypeError):
        asyncio.run(_offline_client(_FakeTransport()).get_messages(
            "me", limit=1, filter=types.ChannelParticipantsSearch))


# --- a TL object where a raw value was given (issue #39) ----------------------


@pytest.mark.parametrize(
    "group, name, before, flag, raw, alias",
    [
        ("bots", "inline-query", ("--bot", "bot", "--query", "q"),
         "--geo-point", '{"lat": 1, "long": 1}', "TypeInputGeoPoint"),
        ("messages", "send-message", (),
         "--formatting-entities", '[{"offset": 0, "length": 1}]', "TypeMessageEntity"),
        ("messages", "send-message", lambda tmp_path: ("--file", _document(tmp_path)),
         "--attributes", '[{"file_name": "a.txt"}]', "TypeDocumentAttribute"),
        ("messages", "forward-messages", ("--messages", "[1]", "--from-peer", "from"),
         "--reply-to", "9", "TypeInputReplyTo"),
        ("messages", "send-message", (),
         "--suggested-post", "5", "TypeSuggestedPost"),
        ("messages", "forward-messages", ("--messages", "[1]", "--from-peer", "from"),
         "--quick-reply-shortcut", '"qa"', "TypeInputQuickReplyShortcut"),
    ],
    ids=["geo_point", "formatting_entities", "attributes", "reply_to", "suggested_post", "quick_reply"],
)
def test_a_raw_value_for_an_object_is_refused_before_the_client_with_a_working_call(
        monkeypatch, transport, capsys, tmp_path, group, name, before, flag, raw, alias):
    before = before(tmp_path) if callable(before) else before
    code, captured = _run(monkeypatch, capsys, group, name, "--entity", "me", *before, flag, raw)

    assert (code, transport.created, transport.requests) == (2, [], []), captured.err
    assert "{} must be".format(flag) in captured.err
    assert CALL_EXAMPLES[alias] in captured.err


def test_the_same_value_in_the_json_arguments_is_refused_too(monkeypatch, transport, capsys):
    payload = '{"message": "x", "formatting_entities": [{"offset": 0}]}'

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--kwargs-json", payload)

    assert (code, transport.created) == (2, [])
    assert "--formatting-entities" in captured.err
    assert CALL_EXAMPLES["TypeMessageEntity"] in captured.err


# --- each example the CLI suggests goes through its command --------------------


def test_the_geo_point_example_reaches_the_inline_query(monkeypatch, transport, capsys):
    transport.input_peers = {"me": types.InputPeerSelf(), "bot": types.InputUser(2, 3)}
    transport.answers = [_bot_results()]

    code, captured = _run(
        monkeypatch, capsys, "bots", "inline-query", "--bot", "bot", "--entity", "me", "--query", "q",
        "--geo-point", CALL_EXAMPLES["TypeInputGeoPoint"])

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, GetInlineBotResultsRequest)
    assert request.geo_point == types.InputGeoPoint(lat=1, long=1)
    _serialized(transport)


@pytest.mark.parametrize(
    "group, name, before, request_type",
    [
        ("messages", "send-message", ("--message", "x"), SendMessageRequest),
        ("messages", "edit-message", ("--message", "5", "--text", "x"), EditMessageRequest),
        ("uploads", "send-file", ("--file", DICE, "--caption", "c"), SendMediaRequest),
    ],
    ids=["send-message", "edit-message", "send-file"],
)
def test_the_message_entity_example_reaches_the_request(
        monkeypatch, transport, capsys, group, name, before, request_type):
    transport.input_peers = SELF
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, group, name, "--entity", "me", *before,
        "--formatting-entities", CALL_EXAMPLES["TypeMessageEntity"])

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, request_type)
    assert list(request.entities) == [types.MessageEntityBold(offset=0, length=1)]
    _serialized(transport)


def test_an_album_takes_one_list_of_entities_per_file(monkeypatch, transport, capsys):
    transport.input_peers = SELF
    album = ("uploads", "send-file", "--entity", "me", "--file", json.dumps([json.loads(DICE)] * 2),
             "--caption", '["a", "b"]')

    code, captured = _run(
        monkeypatch, capsys, *album, "--formatting-entities", '[[{"offset": 0}], [{"offset": 1}]]')

    assert (code, transport.created) == (2, [])
    assert "--formatting-entities" in captured.err and "one list per file" in captured.err

    transport.answers = [_sent()]
    code, captured = _run(
        monkeypatch, capsys, *album, "--formatting-entities", json.dumps([[BOLD], [ITALIC]]))

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMultiMediaRequest)
    assert [[type(entity).__name__ for entity in media.entities or []] for media in request.multi_media] == [
        ["MessageEntityBold"], ["MessageEntityItalic"]]
    _serialized(transport)


def _entities_per_file(request):
    return [[type(entity).__name__ for entity in media.entities or []] for media in request.multi_media]


def test_telethon_cannot_serialize_one_list_per_file_for_a_single_file():
    """Why the nested form is refused for one file: telethon puts it into the
    request as it is, and the wire refuses it, after the client has connected."""
    transport = _FakeTransport()
    transport.answers = [_sent()]

    asyncio.run(_offline_client(transport).send_file(
        "me", types.InputMediaDice(emoticon="x"), caption="c",
        formatting_entities=[[types.MessageEntityBold(0, 1)]]))

    (request,) = transport.requests
    assert isinstance(request, SendMediaRequest)
    with pytest.raises(TypeError, match="a TLObject was expected"):
        bytes(request)


ALBUM = ("--file", json.dumps([json.loads(DICE)] * 2))


@pytest.mark.parametrize(
    "group, name, before, payload",
    [
        ("uploads", "send-file", ("--file", DICE, "--caption", "c"), ("--formatting-entities",)),
        ("uploads", "send-file", (), ("--kwargs-json",)),
        ("messages", "send-message", ("--message", "x", "--file", DICE), ("--formatting-entities",)),
        ("messages", "send-message", ("--message", "x"), ("--formatting-entities",)),
        ("messages", "edit-message", ("--message", "5", "--text", "x"), ("--formatting-entities",)),
    ],
    ids=["send-file", "send-file from JSON", "send-message with a file",
         "send-message without a file", "edit-message"],
)
def test_one_list_per_file_is_refused_where_there_is_one_file(
        monkeypatch, transport, capsys, group, name, before, payload):
    transport.input_peers = SELF
    nested = json.dumps([[BOLD]])
    arguments = payload + ((nested,) if payload[0] == "--formatting-entities" else (
        '{"file": ' + DICE + ', "formatting_entities": ' + nested + '}',))

    code, captured = _run(monkeypatch, capsys, group, name, "--entity", "me", *before, *arguments)

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--formatting-entities" in captured.err and "Traceback" not in captured.err
    if name == "edit-message":
        # No album there: its annotation takes the flat list only.
        assert "must be a list of telethon.tl.types.TypeMessageEntity objects" in captured.err
    else:
        assert "takes one flat list of entities in --formatting-entities" in captured.err
        assert "Nothing was sent" in captured.err


def test_send_message_with_an_album_takes_one_list_per_file(monkeypatch, transport, capsys):
    """`send_message` hands its entities on to `send_file`, which reads one
    list per file for an album: its annotation names the flat list only."""
    transport.input_peers = SELF
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "x",
        *ALBUM, "--formatting-entities", json.dumps([[BOLD]]))

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMultiMediaRequest)
    assert _entities_per_file(request) == [["MessageEntityBold"], []]
    _serialized(transport)


def test_a_flat_list_for_an_album_is_one_list_for_the_whole_album(monkeypatch, transport, capsys):
    """Telethon's own reading: it wraps a flat list into one list, which goes
    to one file, not to each. That is why the help says "for one file"."""
    transport.input_peers = SELF
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, "uploads", "send-file", "--entity", "me", *ALBUM,
        "--caption", '["a", "b"]', "--formatting-entities", json.dumps([BOLD]))

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert sorted(_entities_per_file(request)) == [[], ["MessageEntityBold"]]
    _serialized(transport)


def test_a_positional_album_is_an_album_too(monkeypatch, transport, capsys):
    """`--args-json` gives the album as the second positional argument. The
    branch is read from the call bound as the method is called, `self` left
    out: with `self` in the signature the album landed on `entity`, the file
    read as missing, and the call was refused as a single file."""
    transport.input_peers = SELF
    transport.answers = [_sent()]
    album = json.dumps(["me", [json.loads(DICE), json.loads(DICE)]])

    code, captured = _run(
        monkeypatch, capsys, "uploads", "send-file", "--args-json", album,
        "--caption", '["a", "b"]', "--formatting-entities", json.dumps([[BOLD], [ITALIC]]))

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SendMultiMediaRequest)
    assert _entities_per_file(request) == [["MessageEntityBold"], ["MessageEntityItalic"]]
    _serialized(transport)


def test_a_positional_single_file_is_refused_like_the_flag(monkeypatch, transport, capsys):
    transport.input_peers = SELF

    code, captured = _run(
        monkeypatch, capsys, "uploads", "send-file",
        "--args-json", json.dumps(["me", json.loads(DICE)]), "--caption", "c",
        "--formatting-entities", json.dumps([[BOLD]]))

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "takes one flat list of entities" in captured.err


@pytest.mark.parametrize("group, name", [("uploads", "send-file"), ("messages", "send-message")])
def test_help_names_both_forms_of_the_entities_with_an_example_each(group, name):
    help_text = _help(group, name)
    flat = CALL_EXAMPLES["TypeMessageEntity"]

    assert "a list of telethon.tl.types.TypeMessageEntity objects for one file, brought with $call as in " \
        + flat in help_text
    assert "or one list per file of an album, as in [" + flat + "]" in help_text
    # One list, not one list per file: `edit-message` has no album.
    assert "one list per file" not in _help("messages", "edit-message")


def test_the_document_attribute_example_is_taken(monkeypatch, transport, capsys, tmp_path):
    """An uploaded document takes attributes: the call is taken, and the part
    and the message serialize."""
    transport.input_peers = SELF
    transport.answers = [True, _sent()]

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "x",
        "--file", _document(tmp_path), "--attributes", CALL_EXAMPLES["TypeDocumentAttribute"])

    assert (code, captured.err) == (0, "")
    assert len(_serialized(transport)) == 2


def test_a_dice_takes_no_attributes_and_the_guard_names_the_flag(monkeypatch, transport, capsys):
    """A dice is media already on Telegram: telethon would leave `--attributes`
    out of the request, so the call is refused before a client exists and the
    flag is named (issue #29)."""
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "x",
        "--file", DICE, "--attributes", CALL_EXAMPLES["TypeDocumentAttribute"])

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--attributes" in captured.err


def test_the_reply_to_example_reaches_a_forwarded_message(monkeypatch, transport, capsys):
    transport.input_peers = USER
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, *FORWARD, "--reply-to", CALL_EXAMPLES["TypeInputReplyTo"])

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, ForwardMessagesRequest)
    assert request.reply_to == types.InputReplyToMessage(reply_to_msg_id=9)
    _serialized(transport)


def test_the_suggested_post_example_reaches_the_message(monkeypatch, transport, capsys):
    transport.input_peers = SELF
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, "messages", "send-message", "--entity", "me", "--message", "x",
        "--suggested-post", CALL_EXAMPLES["TypeSuggestedPost"])

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert request.suggested_post == types.SuggestedPost(schedule_date=1797220000)
    _serialized(transport)


def test_the_quick_reply_example_reaches_a_forwarded_message(monkeypatch, transport, capsys):
    transport.input_peers = USER
    transport.answers = [_sent()]

    code, captured = _run(
        monkeypatch, capsys, *FORWARD, "--quick-reply-shortcut", CALL_EXAMPLES["TypeInputQuickReplyShortcut"])

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert request.quick_reply_shortcut == types.InputQuickReplyShortcut(shortcut="qa")
    _serialized(transport)


def test_send_as_is_left_to_telethon_which_resolves_it(monkeypatch, transport, capsys):
    """`forward_messages` annotates `send_as` as a TL peer and documents it as
    an entity: a name is right there, and is not refused."""
    transport.input_peers = dict(USER, channel=types.InputPeerChannel(4, 5))
    transport.answers = [_sent()]

    code, captured = _run(monkeypatch, capsys, *FORWARD, "--send-as", "channel")

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert request.send_as == types.InputPeerChannel(4, 5)
    _serialized(transport)


def test_help_names_the_family_and_a_working_call():
    help_text = _help("messages", "forward-messages")

    assert "--reply-to REPLY_TO" in help_text
    assert CALL_EXAMPLES["TypeInputReplyTo"] in help_text
    # `send-message --reply-to` is an integer: another method, another meaning.
    assert "reply_to_msg_id" not in _help("messages", "send-message")


# --- a filter of the method's own family (issue #37) --------------------------


@pytest.mark.parametrize("name", ["get-messages", "iter-messages"])
def test_messages_refuse_a_participants_filter_before_the_client(monkeypatch, transport, capsys, name):
    transport.input_peers = SELF

    code, captured = _run(
        monkeypatch, capsys, "messages", name, "--entity", "me", "--limit", "1",
        "--filter", "ChannelParticipantsSearch")

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--filter must be a filter class this method takes" in captured.err
    assert "one of InputMessagesFilterEmpty, InputMessagesFilterPhotos" in captured.err
    assert "ChannelParticipants" not in captured.err.split("one of")[1]


@pytest.mark.parametrize("name", ["get-participants", "iter-participants"])
def test_participants_refuse_a_messages_filter_before_the_client(monkeypatch, transport, capsys, name):
    transport.input_peers = CHANNEL

    code, captured = _run(
        monkeypatch, capsys, "chats", name, "--entity", "me", "--limit", "1",
        "--filter", "InputMessagesFilterPhotos")

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--filter must be a filter class this method takes" in captured.err
    assert "one of ChannelParticipantsRecent, ChannelParticipantsAdmins" in captured.err
    assert "InputMessagesFilter" not in captured.err.split("one of")[1]


@pytest.mark.parametrize("name", ["get-messages", "iter-messages"])
def test_a_messages_filter_class_reaches_the_search_request(monkeypatch, transport, capsys, name):
    transport.input_peers = SELF
    transport.answers = [types.messages.MessagesSlice(count=0, messages=[], topics=[], chats=[], users=[])]

    code, captured = _run(
        monkeypatch, capsys, "messages", name, "--entity", "me", "--limit", "1",
        "--filter", "InputMessagesFilterPhotos")

    assert (code, captured.err) == (0, "")
    (request,) = transport.requests
    assert isinstance(request, SearchRequest)
    assert request.filter == types.InputMessagesFilterPhotos()
    _serialized(transport)


def test_a_messages_filter_instance_comes_from_a_call(monkeypatch, transport, capsys):
    transport.input_peers = SELF
    transport.answers = [types.messages.MessagesSlice(count=0, messages=[], topics=[], chats=[], users=[])]

    code, captured = _run(
        monkeypatch, capsys, "messages", "get-messages", "--entity", "me", "--limit", "1",
        "--filter", '{"$call": {"path": "telethon.tl.types.InputMessagesFilterUrl"}}')

    assert (code, captured.err) == (0, "")
    assert transport.requests[0].filter == types.InputMessagesFilterUrl()
    _serialized(transport)


@pytest.mark.parametrize("name", ["get-participants", "iter-participants"])
def test_a_participants_filter_class_reaches_the_request(monkeypatch, transport, capsys, name):
    transport.input_peers = CHANNEL
    transport.answers = [_empty_page(), _empty_page()]

    code, captured = _run(
        monkeypatch, capsys, "chats", name, "--entity", "me", "--limit", "1",
        "--filter", "ChannelParticipantsAdmins")

    assert (code, captured.err) == (0, "")
    # Telethon asks for the total first, then for the participants themselves.
    assert [request.filter for request in transport.requests] == [
        types.ChannelParticipantsRecent(), types.ChannelParticipantsAdmins()]
    assert all(isinstance(request, GetParticipantsRequest) for request in transport.requests)
    _serialized(transport)


def test_a_participants_filter_instance_with_arguments_comes_from_a_call(monkeypatch, transport, capsys):
    transport.input_peers = CHANNEL
    transport.answers = [_empty_page(), _empty_page()]
    search = '{"$call": {"path": "telethon.tl.types.ChannelParticipantsSearch", "kwargs": {"q": "abc"}}}'

    code, captured = _run(
        monkeypatch, capsys, "chats", "get-participants", "--entity", "me", "--limit", "1", "--filter", search)

    assert (code, captured.err) == (0, "")
    assert transport.requests[-1].filter == types.ChannelParticipantsSearch(q="abc")
    _serialized(transport)


def test_a_filter_instance_of_the_other_family_is_refused_before_the_client(monkeypatch, transport, capsys):
    transport.input_peers = CHANNEL
    wrong = '{"$call": {"path": "telethon.tl.types.InputMessagesFilterPhotos"}}'

    code, captured = _run(
        monkeypatch, capsys, "chats", "get-participants", "--entity", "me", "--limit", "1", "--filter", wrong)

    assert (code, transport.created, transport.requests) == (2, [], [])
    assert "--filter" in captured.err and "TypeChannelParticipantsFilter" in captured.err


def test_help_says_the_filter_belongs_to_the_family_of_the_method():
    hint = "a filter class name of this method's family: InputMessagesFilter* for `messages`, ChannelParticipants* for `chats`"

    assert "--filter FILTER" in _help("messages", "get-messages")
    assert hint in _help("messages", "get-messages")
    assert hint in _help("chats", "get-participants")
    # The exact names of the family are in the refusal (`_build_filter`).
