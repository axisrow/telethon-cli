import inspect
import json
import typing

import pytest
from telethon import TelegramClient, utils
from telethon.tl import types

from telethon_cli import serialization
from telethon_cli.errors import CLIError
from telethon_cli.serialization import (
    check_argument,
    flag_hint,
    materialize_payload,
    parse_json_input,
    parse_typed_value,
    scalar_types,
    serialize_result,
)


def test_parse_json_input_wraps_file_read_errors(tmp_path):
    missing_file = tmp_path / "missing.json"

    with pytest.raises(CLIError, match="Unable to read JSON file"):
        parse_json_input(file_path=str(missing_file), default=[])


# --- flag values follow the parameter's annotation (issue #18) ---------------


def test_scalar_types_reads_the_value_types_out_of_an_annotation():
    none = type(None)

    assert scalar_types(str) == {str}
    assert scalar_types(typing.Optional[str]) == {str, none}
    assert scalar_types(typing.Union[str, typing.Sequence[str]]) == {str}
    assert scalar_types(typing.Union[float, int]) == {int, float}
    assert scalar_types(float) == {int, float}
    assert scalar_types(typing.Union[typing.Callable[[], str], str]) == {str}
    # telethon's own names, which it writes but never evaluates.
    assert scalar_types("hints.MessageLike") == {str}
    assert scalar_types("hints.FileLike") == {str}
    assert scalar_types("hints.DateLike") == {int, float, none}
    # Text next to a number does not settle it: a number is an id, text a name.
    assert scalar_types("hints.EntityLike") is None
    assert scalar_types(typing.Optional["hints.EntityLike"]) is None
    assert scalar_types(typing.Union[str, int]) is None
    # A callable's return type is not a value the flag may take.
    assert scalar_types(typing.Optional[typing.Callable[[], str]]) is None
    assert scalar_types(typing.Callable[[int], str]) is None
    # No plain type at all: an object, a forward reference, nothing.
    assert scalar_types(typing.Optional["types.MessageEntityBold"]) is None
    assert scalar_types(inspect.Parameter.empty) is None
    # The types of a list's items are not types of the flag itself (issue #38).
    assert scalar_types(typing.List[int]) is None


@pytest.mark.parametrize(
    "annotation, text, expected",
    [
        # Text stays text, whatever it looks like.
        (str, "12345", "12345"),
        (str, "null", "null"),
        (str, "true", "true"),
        (str, "00123", "00123"),
        (str, '"12345"', "12345"),
        (typing.Optional[str], "null", None),
        (typing.Optional[str], "5", "5"),
        (typing.Union[str, typing.Sequence[str]], "123", "123"),
        (typing.Union[str, typing.Sequence[str]], '["a", "b"]', ["a", "b"]),
        (typing.Union[typing.Callable[[], str], str], "79991234567", "79991234567"),
        ("hints.MessageLike", "12345", "12345"),
        ("hints.FileLike", "2026", "2026"),
        # Numbers and booleans are read as such.
        (int, "10", 10),
        (typing.Union[float, int], "10", 10),
        (typing.Union[float, int], "0.5", 0.5),
        ("hints.DateLike", "3600", 3600),
        (typing.Optional[int], "null", None),
        (bool, "true", True),
        (bool, "TRUE", True),
        (bool, "1", True),
        (bool, "false", False),
        (bool, "0", False),
        (typing.Optional[bool], "null", None),
        # Without a plain type in the annotation: JSON or text, as before.
        (inspect.Parameter.empty, "10", 10),
        (inspect.Parameter.empty, "abc", "abc"),
        (inspect.Parameter.empty, "null", None),
        (inspect.Parameter.empty, "[1, 2]", [1, 2]),
        ("hints.EntityLike", "123", 123),
        ("hints.EntityLike", "me", "me"),
        (typing.Optional["types.MessageEntityBold"], "5", 5),
        # A list the parameter takes as a list.
        (typing.List[int], "[7]", [7]),
    ],
)
def test_parse_typed_value(annotation, text, expected):
    value = parse_typed_value(text, annotation, "--x")

    assert value == expected
    if type(expected) not in (list, type(None)):
        assert type(value) is type(expected)


@pytest.mark.parametrize(
    "annotation, text, message",
    [
        (int, "abc", "--x must be an integer, not 'abc'"),
        (int, "1.0", "--x must be an integer, not '1.0'"),
        (typing.Union[float, int], "abc", "--x must be a number, not 'abc'"),
        (typing.Union[float, int], "null", "--x must be a number, not 'null'"),
        ("hints.DateLike", "tomorrow", "--x must be a number, not 'tomorrow'"),
        (bool, "maybe", "--x must be true or false, not 'maybe'"),
        # A list is all the parameter takes (issue #38).
        (typing.List[int], "7", "--x must be a list of integers, not '7'"),
        (typing.List[int], "{}", "--x must be a list of integers"),
        (typing.List[int], '["x"]', "--x must be a list of integers"),
    ],
)
def test_parse_typed_value_refuses_what_the_annotation_does_not_allow(annotation, text, message):
    with pytest.raises(CLIError, match=message):
        parse_typed_value(text, annotation, "--x")


def test_a_count_is_whole_however_telethon_annotates_it():
    """Telethon annotates `limit` as `float` only to allow `None`; the TL field
    it reaches is an integer (issue #40)."""
    assert parse_typed_value("1", float, "--limit", default=None) == 1
    assert parse_typed_value("0", float, "--limit", default=None) == 0
    assert parse_typed_value("null", float, "--limit", default=None) is None
    for text in ("1.5", "NaN", "Infinity", "true"):
        with pytest.raises(CLIError, match="--limit must be an integer, not '{}'".format(text)):
            parse_typed_value(text, float, "--limit", default=None)

    # A duration is a real number.
    assert parse_typed_value("0.5", float, "--wait-time", default=None) == 0.5


# --- an explicit null means the parameter's default of None (issue #30) ------


@pytest.mark.parametrize(
    "annotation, text, default, expected",
    [
        # `--limit null` is None, not missing: telethon's own "no limit".
        (float, "null", None, None),
        # So is the bool parameter whose Python default is None (silent).
        (bool, "null", None, None),
        # 0 and a number stay numbers, distinct from the missing flag.
        (float, "0", None, 0),
        (float, "7", None, 7),
        # A parameter that takes text keeps the word, default or not
        # (issue #31: a file named null is a file).
        (str, "null", None, "null"),
    ],
)
def test_an_explicit_null_is_read_against_the_parameter_default(annotation, text, default, expected):
    assert parse_typed_value(text, annotation, "--limit", default=default) == expected


@pytest.mark.parametrize(
    "annotation, text, default",
    [
        (float, "null", 0),
        (bool, "null", False),
        (float, "null", inspect.Parameter.empty),
    ],
)
def test_an_explicit_null_is_refused_where_the_default_is_not_none(annotation, text, default):
    with pytest.raises(CLIError):
        parse_typed_value(text, annotation, "--x", default=default)


# --- JSON-like text and numeric paths keep their reading (issue #31) ---------


def test_scalar_types_reads_a_composite_string_annotation():
    file_like = 'typing.Union[hints.FileLike, typing.Sequence[hints.FileLike]]'

    assert scalar_types(file_like) == {str}
    assert scalar_types('typing.Union[int, typing.Sequence[int]]') == {int}


@pytest.mark.parametrize(
    "annotation, text",
    [
        ("hints.MessageLike", '{"a":1}'),
        ("hints.MessageLike", '{"a":"b","z":0}'),
        ("hints.MessageLike", '[123]'),
        (str, '{"a":1}'),
        (str, '[1, 2]'),
        ('typing.Union[hints.FileLike, typing.Sequence[hints.FileLike]]', '12345'),
        ('typing.Union[hints.FileLike, typing.Sequence[hints.FileLike]]', 'null'),
        ('typing.Union[hints.FileLike, typing.Sequence[hints.FileLike]]', 'true'),
    ],
)
def test_json_like_text_stays_the_literal_text(annotation, text):
    assert parse_typed_value(text, annotation, "--message") == text


def test_a_sequence_the_annotation_admits_still_parses():
    file_like = 'typing.Union[hints.FileLike, typing.Sequence[hints.FileLike]]'

    assert parse_typed_value('["a.jpg", "b.jpg"]', file_like, "--file") == ["a.jpg", "b.jpg"]
    # A numeric-looking path inside the list is the path, not a number.
    assert parse_typed_value('["2026"]', file_like, "--file") == ["2026"]
    assert parse_typed_value("[7]", "typing.Union[int, typing.Sequence[int]]", "--ids") == [7]


def test_a_json_object_where_the_annotation_takes_no_object_is_refused():
    with pytest.raises(CLIError):
        parse_typed_value('{"a":1}', int, "--limit")


def test_an_entity_like_object_keeps_the_json_or_text_reading():
    assert parse_typed_value('{"peer": 1}', "hints.EntityLike", "--entity") == {"peer": 1}


def test_json_objects_and_lists_still_go_through_the_payload_helpers(monkeypatch):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)
    peer = {"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}}

    # Even for a text parameter: an object is never text.
    referenced = parse_typed_value('{"$ref": "telethon.TelegramClient"}', str, "--x")
    built = parse_typed_value(json.dumps([peer]), typing.Optional[str], "--x")

    assert referenced is TelegramClient
    assert type(built[0]).__name__ == "PeerUser"


def test_payload_helpers_in_a_flag_still_need_developer_mode():
    with pytest.raises(CLIError, match="developer mode"):
        parse_typed_value('{"$ref": "telethon.TelegramClient"}', str, "--x")


# --- objects in flags, without developer mode (issue #17) -------------------


def test_a_ref_or_call_under_telethon_tl_types_needs_no_developer_mode():
    # There is no developer mode here: the gate would raise.
    filter_class = materialize_payload({"$ref": "telethon.tl.types.ChannelParticipantsAdmins"})
    peer = materialize_payload({"$call": {"path": "telethon.tl.types.PeerUser", "args": [7]}})

    assert filter_class is types.ChannelParticipantsAdmins
    assert type(peer) is types.PeerUser and peer.user_id == 7


def test_a_builder_param_materializes_an_explicit_payload():
    # `--buttons`/`--filter` keep their own object format, but an explicit
    # $ref/$call payload materializes like on any other parameter (PR #60
    # review): telethon.tl.types needs no developer mode.
    markup = parse_typed_value(
        '{"$call": {"path": "telethon.tl.types.ReplyInlineMarkup", "kwargs": {"rows": []}}}',
        typing.Optional["hints.MarkupLike"], "--buttons")
    filter_class = parse_typed_value(
        '{"$ref": "telethon.tl.types.ChannelParticipantsAdmins"}',
        'typing.Union[types.TypeMessagesFilter, typing.Type[types.TypeMessagesFilter]]', "--filter")

    assert type(markup).__name__ == "ReplyInlineMarkup"
    assert filter_class is types.ChannelParticipantsAdmins
    # A class in a row is no button: telethon would drop it without a word and
    # build an empty keyboard (issue #36).
    with pytest.raises(CLIError, match="is not a button"):
        parse_typed_value('[{"$ref": "telethon.tl.types.KeyboardButton"}]',
                          typing.Optional["hints.MarkupLike"], "--buttons")


def test_a_null_for_a_builder_is_the_parameters_own_none():
    # `build_reply_markup` takes None although it has no default.
    assert parse_typed_value("null", typing.Optional["hints.MarkupLike"], "--buttons") is None
    assert parse_typed_value("null", "types.TypeChannelParticipantsFilter", "--filter", default=None) is None
    # So is `--code-callback null`: not set, like omitting the flag.
    assert parse_typed_value("null", typing.Optional[typing.Callable[[], str]], "--code-callback", default=None) is None
    # Hex is never None where the parameter's default says otherwise.
    with pytest.raises(CLIError, match="--key must be hex"):
        parse_typed_value("null", bytes, "--key", default=0)


def test_a_ref_or_call_anywhere_else_still_needs_developer_mode():
    with pytest.raises(CLIError, match="developer mode"):
        materialize_payload({"$ref": "telethon.TelegramClient"})

    with pytest.raises(CLIError, match="developer mode"):
        materialize_payload({"$call": {"path": "telethon.utils.get_peer_id", "args": [1]}})


def test_buttons_are_built_from_json_rows():
    """Two keyboards, each checked by telethon's own ``build_reply_markup``:
    normal and inline buttons cannot share one (issue #36)."""
    normal = parse_typed_value('[["OK", "Cancel"]]', "hints.MarkupLike", "--buttons")
    markup = TelegramClient.build_reply_markup(normal)

    assert type(markup).__name__ == "ReplyKeyboardMarkup"
    assert [[button.text for button in row.buttons] for row in markup.rows] == [["OK", "Cancel"]]

    inline = parse_typed_value(
        '[{"type": "url", "text": "Site", "url": "https://example.org"}]', "hints.MarkupLike", "--buttons")
    markup = TelegramClient.build_reply_markup(inline)

    assert type(markup).__name__ == "ReplyInlineMarkup"
    (button,) = markup.rows[0].buttons
    assert (button.text, button.type.url) == ("Site", "https://example.org")


def test_a_flat_list_of_buttons_is_one_row():
    rows = parse_typed_value('["OK"]', "hints.MarkupLike", "--buttons")

    assert [[item.button.text for item in row] for row in rows] == [["OK"]]


def test_a_whole_keyboard_comes_from_its_type():
    clear = parse_typed_value('{"type": "clear", "selective": true}', "hints.MarkupLike", "--buttons")
    reply = parse_typed_value('{"type": "force_reply", "single_use": true}', "hints.MarkupLike", "--buttons")

    assert (type(clear).__name__, clear.selective) == ("ReplyKeyboardHide", True)
    assert (type(reply).__name__, reply.single_use) == ("ReplyKeyboardForceReply", True)


@pytest.mark.parametrize(
    "text, message",
    [
        ("OK", "--buttons must be JSON rows of buttons"),
        ("5", "--buttons must be JSON rows of buttons"),
        ("true", "--buttons must be JSON rows of buttons"),
        ("2.5", "--buttons must be JSON rows of buttons"),
        ('[["OK"], "x"]', "--buttons must be JSON rows of buttons"),
        ("{}", "--buttons must be JSON rows of buttons"),
        ('[["OK", 5]]', "each button is a string"),
        ('[{"type": "nope", "text": "x"}]', "each button is a string"),
        ('[{"type": "url", "text": "x", "nonsense": 1}]', "the 'url' button takes other arguments"),
        ('[{"type": "switch_inline"}]', "the 'switch_inline' button takes other arguments"),
        # Nothing may vanish without a word (issue #36).
        ("[{}]", "each button is a string"),
        ("[[]]", "--buttons must hold at least one button"),
        ("[]", "--buttons must hold at least one button"),
        (
            '[["OK"], [{"type": "url", "text": "Site", "url": "https://example.org"}]]',
            "You cannot mix inline with normal buttons",
        ),
        ('{"type": "clear", "nonsense": 1}', "the 'clear' button takes other arguments"),
    ],
)
def test_buttons_that_do_not_fit_are_refused(text, message):
    with pytest.raises(CLIError, match=message):
        parse_typed_value(text, "hints.MarkupLike", "--buttons")


def test_filter_takes_a_class_name():
    participants = parse_typed_value(
        "ChannelParticipantsAdmins", "types.TypeChannelParticipantsFilter", "--filter")
    messages = parse_typed_value("InputMessagesFilterPhotoVideo", "types.TypeMessagesFilter", "--filter")

    assert participants is types.ChannelParticipantsAdmins
    assert messages is types.InputMessagesFilterPhotoVideo


def test_an_unknown_filter_names_the_valid_ones():
    with pytest.raises(CLIError, match="one of ChannelParticipantsRecent, ChannelParticipantsAdmins"):
        parse_typed_value("Nope", "types.TypeChannelParticipantsFilter", "--filter")

    with pytest.raises(CLIError, match="--filter must be a filter class"):
        parse_typed_value("[1]", "types.TypeChannelParticipantsFilter", "--filter")


def test_a_filter_of_the_other_family_is_refused():
    """Each method takes its own family: 18 message filters, 8 participants
    filters (issue #37)."""
    with pytest.raises(CLIError, match="--filter must be a filter class this method takes"):
        parse_typed_value("ChannelParticipantsSearch", "types.TypeMessagesFilter", "--filter")

    with pytest.raises(CLIError, match="one of ChannelParticipantsRecent"):
        parse_typed_value("InputMessagesFilterPhotos", "types.TypeChannelParticipantsFilter", "--filter")

    assert len(typing.get_args(types.TypeMessagesFilter)) == 18
    assert len(typing.get_args(types.TypeChannelParticipantsFilter)) == 8


def test_key_and_iv_take_hex():
    assert parse_typed_value("00ff", bytes, "--key") == b"\x00\xff"

    with pytest.raises(CLIError, match="--iv must be hex"):
        parse_typed_value("zz", bytes, "--iv")


def test_bytes_like_values_give_their_bytes():
    """telethon's `iter_download` yields `memoryview` outside its direct branch (issue #44)."""
    expected = {"__type__": "bytes", "hex": "4142"}

    assert serialize_result(b"AB") == expected
    assert serialize_result(bytearray(b"AB")) == expected
    assert serialize_result(memoryview(b"xABx")[1:3]) == expected


@pytest.mark.parametrize(
    "flag",
    ["--callback", "--progress-callback", "--code-callback", "--email-code-callback", "--event"],
)
def test_what_a_flag_cannot_carry_is_refused_as_text(flag):
    with pytest.raises(CLIError, match="which a flag cannot carry"):
        parse_typed_value("something", inspect.Parameter.empty, flag)


def test_what_a_flag_cannot_carry_still_comes_from_a_ref_in_developer_mode(monkeypatch):
    monkeypatch.setattr(serialization, "ensure_developer_mode_enabled", lambda _feature_name: None)

    assert materialize_payload({"$ref": "telethon.utils.get_peer_id"}) is utils.get_peer_id


def test_flag_hint_says_what_the_flag_carries():
    assert flag_hint("link_preview", bool) == "true or false"
    # A count is whole, though telethon annotates it as a number (issue #40).
    assert flag_hint("limit", typing.Union[float, int]) == "an integer"
    assert flag_hint("max_id", int) == "an integer"
    assert flag_hint("message", "hints.MessageLike") == "text"
    assert flag_hint("buttons", "hints.MarkupLike").startswith("JSON rows of buttons")
    assert flag_hint("filter", "types.TypeMessagesFilter") == (
        "a filter class name of this method's family: InputMessagesFilter* for `messages`, "
        "ChannelParticipants* for `chats`")
    assert flag_hint("key", bytes) == "hex"
    assert flag_hint("callback", typing.Callable) == (
        "a callable: only through $ref or $call in developer mode")
    assert flag_hint("entity", "hints.EntityLike") is None
    # A list is a list (issue #38), an object names its family and a working $call (issue #39).
    assert flag_hint("ignored_ids", typing.List[int]) == "a list of integers"
    assert flag_hint("ids", "typing.Union[int, typing.Sequence[int]]") == "an integer or a list of integers"
    assert flag_hint("offset_date", "hints.DateLike", "iter_dialogs") == "Unix time in seconds, UTC"
    assert flag_hint("offset_date", "hints.DateLike", "iter_messages") == "a number"
    assert flag_hint("reply_to", typing.Optional["TypeInputReplyTo"], "forward_messages") == (
        'a telethon.tl.types.TypeInputReplyTo object, brought with $call as in {"$call": {"path": '
        '"telethon.tl.types.InputReplyToMessage", "kwargs": {"reply_to_msg_id": 9}}}')
    # Telethon resolves `send_as` itself: a name or an id is right there.
    assert flag_hint("send_as", typing.Optional["TypeInputPeer"], "forward_messages") is None


def test_a_flag_telethon_does_nothing_with_is_neither_checked_nor_advertised():
    """The forms read here must not undo issue #35: the line of such a flag
    in `--help` is the note alone (how a class could be brought is no advice),
    and a value for it is not refused."""
    note = "telethon 1.46.0 does nothing with it, whatever is given"
    assert flag_hint("use_cache", type) == note

    parameter = inspect.Parameter("use_cache", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=type)
    check_argument(parameter, {"not": "a class"})

    # A flag that does something keeps its form next to the note.
    assert flag_hint("force_sms", bool) == (
        "true or false; deprecated by telethon 1.46.0: the code is not sent as an SMS")
