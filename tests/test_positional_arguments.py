"""One call in three forms: flags, --args-json and --kwargs-json.

PR #60 fixed the send guards (issue #29) and the get-messages default
(issue #30) on the flag path only. The registry kept each method's unbound
signature, self included, so the guards bound a positional JSON argument to
self: a positional limit was not seen (get-messages --args-json with a limit
exited 2 after connecting), and an album given positionally was sent without
the --buttons and --ttl that --file is refused for. The arguments were also
bound only once the client had connected and authorized (issue #52).

What runs here through the CLI runs the real telethon methods on the
scripted sender, without network: what is asserted is the TLRequest that
leaves the client, or that none was sent and no client was made.
"""
import argparse
import asyncio
import datetime
import inspect
import json

import pytest
from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.tl import types
from telethon.tl.functions.messages import (
    GetHistoryRequest,
    SendMediaRequest,
    SendMessageRequest,
    SendMultiMediaRequest,
)

from telethon_cli import app, registry, runtime
from telethon_cli.errors import CLIError


DATE = datetime.datetime(2026, 1, 1)
DICE = {"$call": {"path": "telethon.tl.types.InputMediaDice", "kwargs": {"emoticon": "🎲"}}}
DICE_TEXT = json.dumps(DICE)
ALBUM_TEXT = json.dumps([DICE, DICE])
CLIENT_FLAGS = ("--session", "qa", "--api-id", "100", "--api-hash", "hash")
COMMANDS = {command.name: command for command in registry.discover_public_commands()}


def _sent():
    """An Updates answer that maps to no message: enough for one dispatch."""
    return types.Updates(updates=[], users=[], chats=[], date=DATE, seq=0)


@pytest.fixture
def offline(transport, monkeypatch):
    """The scripted sender; the gate the real client gets is not under test."""
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    return transport


def _run(capsys, method, *arguments):
    """The command of telethon's ``method`` on the scripted sender:
    (exit code, its output and error text)."""
    command = COMMANDS[method]
    code = app.main([command.group, command.cli_name, *arguments, *CLIENT_FLAGS, "--output", "json"])
    return code, capsys.readouterr()


def _in_form(form, names, values):
    """The same arguments, written as one flag per parameter, as ``--args-json``
    in the method's order, or as ``--kwargs-json``."""
    pairs = dict(zip(names, values))
    if form == "flags":
        return [part for name, value in pairs.items()
                for part in ("--" + name, value if isinstance(value, str) else json.dumps(value))]
    if form == "args-json":
        return ["--args-json", json.dumps(values)]
    return ["--kwargs-json", json.dumps(pairs)]


IN_EVERY_FORM = pytest.mark.parametrize("form", ["flags", "args-json", "kwargs-json"])


# --- the registry keeps the signature the method is called with ---------------


def test_a_command_signature_is_the_one_its_method_is_called_with():
    """The root of it (issue #52): the registry kept the unbound signature,
    `self` included, and a positional argument bound to it."""
    client = TelegramClient(MemorySession(), 1, "hash")
    for command in COMMANDS.values():
        if not command.write:
            assert command.signature == inspect.signature(getattr(client, command.name)), command.name


# --- the flags telethon drops are refused from positional JSON too (issue #29) --


DROPPED = pytest.mark.parametrize("method, names, values, flags, refused", [
    # `file` is keyword-only in send_message: the entity and the message are
    # all a positional JSON can carry there.
    ("send_message", ("entity", "message"), ("me", "x"),
     ("--file", DICE_TEXT, "--noforwards", "true"), ("--noforwards",)),
    ("send_message", ("entity", "message"), ("me", "x"),
     ("--invert-media", "true"), ("--invert-media",)),
    ("send_file", ("entity", "file"), ("me", [DICE, DICE]),
     ("--buttons", '[["OK"]]', "--ttl", "60"), ("--buttons", "--ttl")),
    ("send_message", ("entity", "message"), ("me", "x"),
     ("--file", ALBUM_TEXT, "--buttons", '[["OK"]]'), ("--buttons",)),
], ids=["send-message-file", "send-message-text", "send-file-album", "send-message-album"])


@IN_EVERY_FORM
@DROPPED
def test_a_dropped_flag_is_refused_however_the_branch_is_given(
        offline, capsys, form, method, names, values, flags, refused):
    offline.answers = [_sent()]

    code, captured = _run(capsys, method, *_in_form(form, names, values), *flags)

    assert (code, captured.out) == (2, "")
    assert all(flag in captured.err for flag in refused), captured.err
    assert (offline.created, offline.requests) == ([], [])


KEPT = pytest.mark.parametrize("method, names, values, flags, request_type, reaches", [
    ("send_message", ("entity", "message"), ("me", "x"),
     ("--file", DICE_TEXT), SendMediaRequest, ()),
    ("send_message", ("entity", "message"), ("me", "x"),
     ("--noforwards", "true"), SendMessageRequest, ("noforwards",)),
    # The album row does not apply to a single file: its buttons reach.
    ("send_file", ("entity", "file"), ("me", DICE),
     ("--buttons", '[["OK"]]'), SendMediaRequest, ("reply_markup",)),
    ("send_file", ("entity", "file"), ("me", [DICE, DICE]), (), SendMultiMediaRequest, ()),
], ids=["send-message-file", "send-message-noforwards", "single-file-buttons", "send-file-album"])


@IN_EVERY_FORM
@KEPT
def test_the_rest_of_the_branch_still_sends(
        offline, capsys, form, method, names, values, flags, request_type, reaches):
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    code, captured = _run(capsys, method, *_in_form(form, names, values), *flags)

    assert (code, captured.err) == (0, ""), captured.err
    (request,) = offline.requests
    assert isinstance(request, request_type)
    assert all(getattr(request, name) is not None for name in reaches)


# --- a Message that carries media takes the road of a file (issue #29) --------


def _message_object(**fields):
    """A Message as a flag or `--kwargs-json` can carry it: built by `$call`."""
    return {"$call": {"path": "telethon.tl.types.Message", "kwargs": dict({
        "id": 1,
        "peer_id": {"$call": {"path": "telethon.tl.types.PeerUser", "args": [1]}},
        "date": 1767225600,
        "message": "hi",
    }, **fields)}}


WITH_MEDIA = _message_object(media={
    "$call": {"path": "telethon.tl.types.MessageMediaDice", "kwargs": {"value": 1, "emoticon": "🎲"}}})
ATTRIBUTE = {"$call": {"path": "telethon.tl.types.DocumentAttributeFilename",
                       "kwargs": {"file_name": "as.txt"}}}


def test_send_message_of_a_message_with_media_leaves_the_flags_out(offline):
    """What telethon 1.46.0 itself does: a Message that carries media is handed
    to send_file with a subset of the flags, and send_file swallows the rest.
    The flags only the file branch reads go nowhere as well: a photo that
    already exists is resent as it is, whatever force_document says."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent(), _sent()]
    client = runtime.TelegramClient("qa", 100, "hash")
    fields = dict(id=1, peer_id=types.PeerUser(user_id=1), date=DATE, message="hi")

    asyncio.run(client.send_message(
        "me", types.Message(media=types.MessageMediaDice(value=1, emoticon="🎲"), **fields),
        noforwards=True, invert_media=True, clear_draft=True,
        update_stickersets_order=True, allow_paid_floodskip=True, schedule_repeat_period=60))
    (dice,) = offline.requests
    assert isinstance(dice, SendMediaRequest)
    assert (dice.noforwards, dice.invert_media, dice.clear_draft,
            dice.update_stickersets_order, dice.allow_paid_floodskip,
            dice.schedule_repeat_period) == (None, None, False, None, None, None)

    photo = types.Photo(id=5, access_hash=6, file_reference=b"", date=DATE, sizes=[], dc_id=2)
    asyncio.run(client.send_message(
        "me", types.Message(media=types.MessageMediaPhoto(photo=photo), **fields),
        force_document=True, attributes=[types.DocumentAttributeFilename(file_name="as.txt")],
        thumb="thumb.jpg", supports_streaming=True, nosound_video=True))
    # One request, so the thumb was not uploaded: the photo went as it is.
    (resend,) = offline.requests[1:]
    assert isinstance(resend, SendMediaRequest)
    assert resend.media == types.InputMediaPhoto(types.InputPhoto(5, 6, b""))


@pytest.mark.parametrize("arguments, refused", [
    (("--entity", "me", "--message", json.dumps(WITH_MEDIA), "--noforwards", "true",
      "--clear-draft", "true"), ("--noforwards", "--clear-draft")),
    (("--kwargs-json", json.dumps({"entity": "me", "message": WITH_MEDIA,
                                   "allow_paid_stars": 5, "schedule_repeat_period": 60})),
     ("--allow-paid-stars", "--schedule-repeat-period")),
    (("--entity", "me", "--message", json.dumps(WITH_MEDIA), "--force-document", "true",
      "--supports-streaming", "true", "--nosound-video", "true"),
     ("--force-document", "--supports-streaming", "--nosound-video")),
    (("--kwargs-json", json.dumps({"entity": "me", "message": WITH_MEDIA,
                                   "attributes": [ATTRIBUTE], "thumb": "thumb.jpg"})),
     ("--attributes", "--thumb")),
], ids=["flags", "kwargs-json", "file-branch-flags", "file-branch-kwargs"])
def test_flags_a_message_with_media_drops_are_refused(offline, capsys, arguments, refused):
    offline.answers = [_sent()]

    code, captured = _run(capsys, "send_message", *arguments)

    assert (code, captured.out) == (2, "")
    assert all(flag in captured.err for flag in refused), captured.err
    assert (offline.created, offline.requests) == ([], [])


def test_a_message_with_media_still_resends_with_none_of_the_flags(offline, capsys):
    """The row refuses the flags, not the resend."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    code, captured = _run(
        capsys, "send_message", "--entity", "me", "--message", json.dumps(WITH_MEDIA))

    assert (code, captured.err) == (0, "")
    (request,) = offline.requests
    assert isinstance(request, SendMediaRequest)
    assert isinstance(request.media, types.InputMediaDice)


def test_a_message_without_media_still_resends_with_noforwards(offline, capsys):
    """The row is for a Message that carries media: without it the message goes
    to the text request, which forwards noforwards."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    code, captured = _run(
        capsys, "send_message", "--entity", "me",
        "--message", json.dumps(_message_object()), "--noforwards", "true")

    assert (code, captured.err) == (0, "")
    (request,) = offline.requests
    assert isinstance(request, SendMessageRequest)
    assert request.noforwards is True


# --- get-messages reads one message by default, however the call is written (#30) --


def _message(message_id):
    return types.Message(id=message_id, peer_id=types.PeerUser(user_id=1), date=DATE, message="hello")


def _page(*messages):
    # A slice: a plain Messages answer would end the paging by itself.
    return types.messages.MessagesSlice(count=100, messages=list(messages), chats=[], users=[], topics=[])


@IN_EVERY_FORM
@pytest.mark.parametrize("values, last_message, requests, first_limit, found", [
    (("me",), 5000, 1, 1, 1),  # no limit: one message, the history is not paged
    (("me", 5), 3, 1, 5, 1),
    (("me", 0), 3, 1, 1, 0),  # 0 is a number, not a missing limit: the total probe only
    (("me", None), 5000, 2, 100, 1),  # an explicit null: no limit, telethon pages
], ids=["default", "5", "0", "null"])
def test_get_messages_reads_what_the_limit_says_in_every_form(
        offline, capsys, form, values, last_message, requests, first_limit, found):
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_page(_message(last_message)), _page()]

    code, captured = _run(capsys, "get_messages", *_in_form(form, ("entity", "limit"), values))

    assert (code, captured.err) == (0, ""), captured.err
    assert len(offline.requests) == requests
    assert offline.requests[0].limit == first_limit
    assert len(json.loads(captured.out)) == found


def test_get_messages_positional_entity_with_a_range_keeps_the_range_default(offline, capsys):
    """An entity given positionally with a min_id + max_id pair: the range's
    own default, the whole range."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_page(_message(7))]

    code, captured = _run(
        capsys, "get_messages", "--args-json", '["me"]', "--min-id", "5", "--max-id", "10")

    assert (code, captured.err) == (0, "")
    (request,) = offline.requests
    assert isinstance(request, GetHistoryRequest)
    assert request.limit == 100


# --- the call is bound before a client exists (issue #52) ---------------------


def _required(command):
    """The parameters a call of ``command`` cannot do without."""
    return [
        parameter.name for parameter in command.signature.parameters.values()
        if parameter.default is inspect.Parameter.empty and parameter.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    ]


REQUIRED = [
    (command, parameter) for command in COMMANDS.values() if not command.write
    for parameter in _required(command)
]


def _no_client(*_args, **_kwargs):
    raise AssertionError("a client was made for a call that does not bind")


@pytest.mark.parametrize("command, missing", REQUIRED, ids=[
    "{}-{}".format(command.cli_name, parameter) for command, parameter in REQUIRED])
def test_a_missing_required_parameter_is_refused_before_any_client(monkeypatch, command, missing):
    """Every required parameter of every command is named where it used to
    connect, authorize, and only then fail."""
    monkeypatch.setattr(runtime, "create_client", _no_client)
    given = {parameter: "x" for parameter in _required(command) if parameter != missing}

    with pytest.raises(CLIError) as refused:
        runtime.run_public_command(argparse.Namespace(), command, [], given)

    assert str(refused.value) == "Invalid arguments for {}: missing a required argument: '{}'".format(
        command.dotted_path, missing)


def test_a_missing_parameter_is_refused_before_any_client_even_without_credentials(
        monkeypatch, offline, capsys):
    """With an empty configuration the missing parameter was reported as a
    missing API key, after a client had been made for the call."""
    for key in ("TG_API_ID", "TG_API_HASH", "TG_SESSION", "TELETHON_API_ID", "TELETHON_API_HASH"):
        monkeypatch.delenv(key, raising=False)
    offline.answers = [_sent()]

    code = app.main(["messages", "send-message", "--message", "hi", "--output", "json"])
    captured = capsys.readouterr()

    assert (code, captured.out) == (2, "")
    assert captured.err.endswith(": missing a required argument: 'entity'\n")
    assert (offline.created, offline.requests) == ([], [])


@pytest.mark.parametrize("arguments, message", [
    (("--entity", "me", "--args-json", '["me"]', "--message", "hi"),
     "multiple values for argument 'entity'"),
    (("--message", "hi", "--args-json", '["me", "hi"]'),
     "multiple values for argument 'message'"),
    (("--args-json", '["me", "hi", "extra"]'), "too many positional arguments"),
    (("--entity", "me", "--message", "hi", "--kwargs-json", '{"noforward": true}'),
     "got an unexpected keyword argument 'noforward'"),
], ids=["entity-twice", "both-twice", "extra-positional", "unknown-kwarg"])
def test_a_call_that_does_not_bind_never_makes_a_client(offline, capsys, arguments, message):
    offline.answers = [_sent()]

    code, captured = _run(capsys, "send_message", *arguments)

    assert (code, captured.out) == (2, "")
    assert message in captured.err
    assert "telethon.client.messages.MessageMethods.send_message" in captured.err
    assert (offline.created, offline.requests) == ([], [])


def test_a_limit_given_positionally_and_by_flag_never_makes_a_client(offline, capsys):
    """The audit's exit 2 after connecting: the positional limit was bound to
    `self`, unseen, and the default collided with it at the call."""
    offline.answers = [_sent()]

    code, captured = _run(capsys, "get_messages", "--args-json", '["me", 5]', "--limit", "5")

    assert (code, captured.out) == (2, "")
    assert "multiple values for argument 'limit'" in captured.err
    assert (offline.created, offline.requests) == ([], [])


def test_flags_positional_json_and_keyword_json_make_one_call(offline, capsys, tmp_path):
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent(), _sent()]
    (tmp_path / "args.json").write_text('["me"]', encoding="utf-8")
    (tmp_path / "kwargs.json").write_text('{"link_preview": false}', encoding="utf-8")

    for json_arguments in (
            ("--args-json", '["me"]', "--kwargs-json", '{"link_preview": false}'),
            ("--args-file", str(tmp_path / "args.json"),
             "--kwargs-file", str(tmp_path / "kwargs.json"))):
        code, captured = _run(capsys, "send_message", *json_arguments, "--message", "hi")

        assert (code, captured.err) == (0, ""), captured.err
        (request,) = offline.requests
        assert isinstance(request, SendMessageRequest)
        assert (request.message, request.no_webpage) == ("hi", True)
        offline.requests = []


def test_the_static_method_is_bound_like_any_other_command(offline, capsys):
    """`buttons build-reply-markup` is telethon's one static command: its only
    parameter is the command's first argument, not a `self`."""
    code, captured = _run(capsys, "build_reply_markup")

    assert (code, captured.out) == (2, "")
    assert "missing a required argument: 'buttons'" in captured.err
    assert offline.created == []

    # One argument, bound to the first parameter: rows of buttons, a button
    # itself brought with `$call`.
    button = {"$call": {"path": "telethon.tl.types.KeyboardButton", "kwargs": {
        "text": "OK", "type": {"$call": {"path": "telethon.tl.types.ButtonTypeDefault"}}}}}
    code, captured = _run(capsys, "build_reply_markup", "--args-json", json.dumps([[button]]))

    assert (code, captured.err) == (0, "")
    markup = json.loads(captured.out)
    assert markup["_"] == "ReplyKeyboardMarkup"
    assert [item["text"] for row in markup["rows"] for item in row["buttons"]] == ["OK"]

    # A list with no rows used to give an empty markup; the CLI refuses that
    # without making a client for it (issue #36).
    created = list(offline.created)
    code, captured = _run(capsys, "build_reply_markup", "--args-json", "[[]]")

    assert (code, captured.out) == (2, "")
    assert offline.created == created
    assert "must hold at least one button" in captured.err


class _Methods:
    """Stands for a mixin a telethon upgrade adds: a regular, a static and a
    class method."""

    __module__ = "telethon.client.greeting"

    async def regular(self, who, punct="!"):
        """Says who."""
        return who + punct

    @staticmethod
    def build(what):
        """Builds what."""
        return "built " + what

    @classmethod
    def greet(cls, who):
        """Greets who."""
        return "hello " + who


class _ProbedClient(_Methods, TelegramClient):
    pass


class _GreetingClient(_Methods):
    """The client the probed commands run on: connected and authorized."""

    made = []

    def __init__(self, session, api_id, api_hash, **options):
        _GreetingClient.made.append(session)

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return True


@pytest.fixture
def greeting(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(registry, "TelegramClient", _ProbedClient)
    monkeypatch.setattr(runtime, "TelegramClient", _GreetingClient)
    monkeypatch.setattr(runtime, "attach_rpc_gate", lambda *args, **kwargs: None)
    _GreetingClient.made = []
    registry.discover_public_commands.cache_clear()
    yield {command.name: command for command in registry.discover_public_commands()}
    registry.discover_public_commands.cache_clear()


@pytest.mark.parametrize("kind, answer", [
    ("regular", "you!"), ("build", "built you"), ("greet", "hello you")])
def test_regular_static_and_class_methods_bind_their_first_parameter(greeting, kind, answer):
    """A regular method's `self` is dropped, a static method keeps its first
    parameter and a class method has lost `cls` already: in each, the
    positional argument is the command's first parameter."""
    command = greeting[kind]
    first = next(iter(command.signature.parameters.values()))
    assert first.default is inspect.Parameter.empty
    namespace = argparse.Namespace(
        api_id=100, api_hash="hash", session=None, password=None, env_file=None)

    with pytest.raises(CLIError, match="missing a required argument: '{}'".format(first.name)):
        runtime.run_public_command(namespace, command, [], {})
    assert _GreetingClient.made == []

    assert runtime.run_public_command(namespace, command, ["you"], {}) == answer
    assert len(_GreetingClient.made) == 1


# --- the issue #31 cases, from JSON as from flags -----------------------------


@IN_EVERY_FORM
@pytest.mark.parametrize("text", ['{"a":"b","z":0}', "[123]"])
def test_json_like_text_is_the_message_in_every_form(offline, capsys, form, text):
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    code, captured = _run(capsys, "send_message", *_in_form(form, ("entity", "message"), ("me", text)))

    assert (code, captured.err) == (0, "")
    (request,) = offline.requests
    assert isinstance(request, SendMessageRequest)
    assert (request.message, request.entities) == (text, [])


@IN_EVERY_FORM
def test_a_numeric_looking_path_stays_a_path_in_every_form(offline, capsys, form):
    """The JSON forms carry a string as the string it is: telethon's own
    refusal is the file-shaped one, and nothing is sent."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    with pytest.raises(ValueError, match="Failed to convert 12345"):
        _run(capsys, "send_file", *_in_form(form, ("entity", "file"), ("me", "12345")))

    assert offline.requests == []


def test_a_json_null_is_none_not_a_path(offline, capsys):
    """Where the forms do differ, as the issue allows: an explicit JSON source
    need not read as text. `--file null` is the path "null"; a JSON null is
    None, and send_message sends its text alone."""
    offline.input_peers = {"me": types.InputPeerSelf()}
    offline.answers = [_sent()]

    code, captured = _run(
        capsys, "send_message", "--args-json", '["me", "hi"]', "--kwargs-json", '{"file": null}')

    assert (code, captured.err) == (0, "")
    (request,) = offline.requests
    assert isinstance(request, SendMessageRequest)
    assert request.message == "hi"
