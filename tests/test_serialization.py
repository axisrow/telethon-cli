import inspect
import json
import typing

import pytest
from telethon import TelegramClient

from telethon_cli import serialization
from telethon_cli.errors import CLIError
from telethon_cli.serialization import parse_json_input, parse_typed_value, scalar_types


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
    ],
)
def test_parse_typed_value_refuses_what_the_annotation_does_not_allow(annotation, text, message):
    with pytest.raises(CLIError, match=message):
        parse_typed_value(text, annotation, "--x")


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
