import collections.abc
import dataclasses
import functools
import inspect
import json
from pathlib import Path
import typing

from .errors import CLIError
from .resolver import import_dotted_path
from .runtime import LOCATION_FORM, MEDIA_FORM, refuse_client
from .settings import ensure_developer_mode_enabled

try:
    from telethon.tl.tlobject import TLObject
except ImportError:  # pragma: no cover - covered once bootstrap runs
    TLObject = None

try:
    from telethon.tl import types as telethon_types
except ImportError:  # pragma: no cover - covered once bootstrap runs
    telethon_types = None

try:
    from telethon.tl.custom.button import Button
except ImportError:  # pragma: no cover - covered once bootstrap runs
    Button = None

try:
    from telethon.tl.custom.messagebutton import MessageButton
except ImportError:  # pragma: no cover - covered once bootstrap runs
    MessageButton = None

try:
    from telethon.events.common import EventBuilder
except ImportError:  # pragma: no cover - covered once bootstrap runs
    EventBuilder = None

try:
    from telethon import TelegramClient
except ImportError:  # pragma: no cover - covered once bootstrap runs
    TelegramClient = None


try:
    import telethon.hints
except ImportError:  # pragma: no cover - covered once bootstrap runs
    telethon_hints = None
else:
    telethon_hints = telethon.hints


def _call_from_spec(spec):
    if not isinstance(spec, dict) or "path" not in spec:
        raise CLIError("$call payload must be an object with a 'path' field")

    args = materialize_payload(spec.get("args", []))
    kwargs = materialize_payload(spec.get("kwargs", {}))
    if not isinstance(args, list):
        raise CLIError("$call args must decode to a list")
    if not isinstance(kwargs, dict):
        raise CLIError("$call kwargs must decode to an object")

    target = import_dotted_path(spec["path"], project_only=False)
    # No client exists outside create_client, whichever way it is asked for.
    refuse_client(target, "`$call`")
    try:
        result = target(*args, **kwargs)
    except (AttributeError, ImportError, TypeError, ValueError) as exc:
        raise CLIError("Failed to materialize '$call' for '{}': {}".format(spec["path"], exc)) from exc

    refuse_client(result, "`$call`")

    if inspect.isawaitable(result):
        raise CLIError("Awaitable '$call' values are not supported in JSON payloads")

    return result


# The constructors of telethon's TL layer are plain data: a `$ref` or `$call`
# under telethon.tl.types needs no developer mode, so a flag can carry an
# object. Everything else still does.
DATA_PATHS = "telethon.tl.types."


def _require_developer_mode_unless_data(path, feature_name):
    if not (isinstance(path, str) and path.startswith(DATA_PATHS)):
        ensure_developer_mode_enabled(feature_name)


def materialize_payload(value):
    if isinstance(value, list):
        return [materialize_payload(item) for item in value]

    if isinstance(value, dict):
        if set(value) == {"$ref"}:
            _require_developer_mode_unless_data(value["$ref"], "JSON $ref materialization")
            return import_dotted_path(value["$ref"], project_only=False)
        if set(value) == {"$call"}:
            spec = value["$call"]
            path = spec.get("path") if isinstance(spec, dict) else None
            _require_developer_mode_unless_data(path, "JSON $call materialization")
            return _call_from_spec(spec)
        return {key: materialize_payload(item) for key, item in value.items()}

    return value


def parse_json_input(text=None, file_path=None, *, default):
    if text and file_path:
        raise CLIError("Use either inline JSON or a JSON file, not both")
    if text is None and file_path is None:
        return default

    if file_path:
        try:
            raw = Path(file_path).read_text(encoding="utf-8")
        except OSError as exc:
            raise CLIError("Unable to read JSON file '{}': {}".format(file_path, exc)) from exc
    else:
        raw = text
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CLIError("Invalid JSON payload: {}".format(exc)) from exc
    return materialize_payload(payload)


def parse_cli_value(value):
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return value
    return materialize_payload(decoded)


_NOT_JSON = object()
_PLAIN_TYPES = (str, int, float, bool)
_TYPE_WORDS = {str: "text", int: "an integer", float: "a number", bool: "true or false"}
_ITEM_WORDS = {str: "text", int: "integers", float: "numbers"}


@functools.lru_cache(maxsize=None)
def _read_annotation(text):
    """Telethon's own annotation strings, read once (issue #31:
    ``typing.Union[hints.FileLike, typing.Sequence[hints.FileLike]]`` used to
    stay a string, and the flag kept the JSON-or-text reading, so a number
    became a file). Only telethon's own names appear in such a string: what
    ``telethon.hints`` and ``telethon.tl.types`` define (``hints.MessageLike``,
    ``types.GeoPoint``, and the ``Type…`` families such as
    ``TypeInputReplyTo``, which are defined in ``telethon.tl.types`` itself)
    and ``typing``; one that does not resolve keeps the JSON-or-text reading."""
    if telethon_hints is None or telethon_types is None:  # pragma: no cover
        return text
    try:
        return eval(text, {**vars(telethon_types), "typing": typing,
                           "hints": telethon_hints, "types": telethon_types})
    except Exception:
        return text


def _resolve(annotation):
    """telethon annotates with names it never evaluates (``hints.MessageLike``):
    those stand for what ``telethon.hints`` defines. A composite written as one
    string is read against telethon's own namespaces."""
    if isinstance(annotation, typing.ForwardRef):
        annotation = getattr(annotation, "__forward_arg__", None)
    if isinstance(annotation, str):
        if annotation.startswith("hints.") and telethon_hints is not None:
            return getattr(telethon_hints, annotation[len("hints."):], annotation)
        return _read_annotation(annotation)
    return annotation


def scalar_types(annotation):
    """The plain value types a flag may take by its parameter's annotation, or
    ``None`` when the annotation does not settle it and the value keeps the
    JSON-or-text reading: an object, no annotation, text next to a number
    (``EntityLike``, where a number is an id and text is a name), or nothing
    but a list (issue #38: the types of a list's items are not types of the
    flag itself, and ``--ignored-ids 7`` used to pass).

    The plain types (``str``, ``int``, ``float``, ``bool``) are returned, with
    ``NoneType`` where ``None`` is allowed and ``int`` wherever ``float`` is.
    """
    if annotation is inspect.Parameter.empty:
        return None
    found = set()
    pending = [annotation]
    while pending:
        item = _resolve(pending.pop())
        if item in _PLAIN_TYPES or item is type(None):
            found.add(item)
        elif typing.get_origin(item) not in (typing.Callable, collections.abc.Callable, *_SEQUENCE_ORIGINS):
            # A callable's own types, and a list's items, are not values the
            # flag may take: `_item_types` reads the items.
            pending.extend(typing.get_args(item))

    if float in found:
        found.add(int)
    if not found - {type(None)} or (str in found and int in found):
        return None
    return found


# Telethon annotates a count as `float` only to allow `None`; the TL field it
# reaches is an integer, and a fraction fails to serialize the request
# (`struct.error`) once the client has connected (issue #40). tests hold the
# row to the real requests.
WHOLE_NUMBERS = frozenset({"limit"})


def _scalars(parameter, annotation):
    """`scalar_types`, with a count kept whole."""
    allowed = scalar_types(annotation)
    if allowed is not None and parameter in WHOLE_NUMBERS:
        allowed = allowed - {float}
    return allowed


def _describe_types(allowed):
    kinds = [kind for kind in (bool, int, float, str) if kind in allowed]
    if int in allowed and float in allowed:
        kinds.remove(int)
    return " or ".join(_TYPE_WORDS[kind] for kind in kinds)


# Where telethon resolves a parameter itself although it annotates a TL class:
# `forward_messages` documents `send_as` as an entity and calls
# `get_input_entity` on it. A name or an id is right there, and is not refused.
RESOLVED_BY_TELETHON = frozenset({("forward_messages", "send_as")})
# Where a method annotates one constructor and the TL request names the family:
# `inline_query` says `types.GeoPoint`, `GetInlineBotResultsRequest` takes
# `TypeInputGeoPoint`. Checked against the family the request takes.
REQUEST_FAMILIES = {"geo_point": "TypeInputGeoPoint"}
# Parameters telethon instantiates itself: a class is as good as an instance.
CLASS_OR_INSTANCE = frozenset({"filter"})
# A working `$call` for a TL family, by the `Type…` name telethon gives it.
# tests/test_object_flags.py sends each one through its command.
CALL_EXAMPLES = {
    "TypeInputGeoPoint": (
        '{"$call": {"path": "telethon.tl.types.InputGeoPoint", "kwargs": {"lat": 1, "long": 1}}}'),
    "TypeMessageEntity": (
        '[{"$call": {"path": "telethon.tl.types.MessageEntityBold",'
        ' "kwargs": {"offset": 0, "length": 1}}}]'),
    "TypeDocumentAttribute": (
        '[{"$call": {"path": "telethon.tl.types.DocumentAttributeFilename",'
        ' "kwargs": {"file_name": "a.txt"}}}]'),
    "TypeInputReplyTo": (
        '{"$call": {"path": "telethon.tl.types.InputReplyToMessage",'
        ' "kwargs": {"reply_to_msg_id": 9}}}'),
    "TypeInputQuickReplyShortcut": (
        '{"$call": {"path": "telethon.tl.types.InputQuickReplyShortcut",'
        ' "kwargs": {"shortcut": "qa"}}}'),
    "TypeSuggestedPost": (
        '{"$call": {"path": "telethon.tl.types.SuggestedPost",'
        ' "kwargs": {"schedule_date": 1797220000}}}'),
}
# `iter_dialogs` calls `.timestamp()` on the offset date it was given, which a
# number does not have (telethon's client/dialogs.py): these two read a number
# as the date it names (issue #41). The other date parameters take a number as
# telethon documents (`schedule`) and are left alone.
UNIX_TIME_PARAMETERS = frozenset({("get_dialogs", "offset_date"), ("iter_dialogs", "offset_date")})
# Where a method takes one list deeper than its annotation says: `send_message`
# hands `formatting-entities` on to `send_file`, which takes one list per file
# of an album. Whether the call is an album is `runtime`'s to say.
NESTED_FORMS = frozenset({("send_message", "formatting_entities")})

_OBJECT_SHAPES = (
    "a telethon.tl.types.{} object",
    "a list of telethon.tl.types.{} objects",
    "a list of telethon.tl.types.{} objects for one file",
)
_NOT_CARRIED = "{}, which a flag cannot carry: bring it with $ref or $call in developer mode"


_UNBUILT = object()
# The constructors of a button, by the `type` of its JSON object.
_BUTTON_TYPES = (
    "text", "inline", "url", "switch_inline", "auth",
    "request_phone", "request_location", "request_poll", "game", "buy",
)
# The constructors of a whole keyboard, by the `type` of its JSON object.
_KEYBOARD_TYPES = ("clear", "force_reply")


def _constructed(flag, kind, options):
    """``Button.<kind>(**options)``: whatever telethon refuses is the user's."""
    try:
        return getattr(Button, kind)(**options)
    except (AttributeError, TypeError, ValueError) as exc:
        # The arguments are the user's: whatever telethon rejects them with.
        raise CLIError("{}: the {!r} button takes other arguments ({})".format(
            flag, kind, exc)) from None


def _is_button(item):
    return Button is not None and isinstance(
        item, (Button, MessageButton, telethon_types.KeyboardButton, telethon_types.KeyboardInlineButton))


def _is_markup(value):
    return telethon_types is not None and isinstance(
        value, typing.get_args(telethon_types.TypeReplyMarkup))


def _check_markup(value, flag):
    """The value of a `buttons` parameter, read by telethon's own
    ``build_reply_markup`` (a static method: no client, no network), so that
    what it drops without a word or refuses later is refused here, before a
    client exists (issue #36): inline and normal buttons in one keyboard, an
    item that is no button, an empty keyboard. Returns ``value``."""
    if value is None or _is_button(value) or _is_markup(value):
        return value
    if not isinstance(value, (list, tuple)):
        raise CLIError("{}: {!r} is not a keyboard: JSON rows of buttons, or a reply markup "
                       "brought with $call".format(flag, value))
    rows = [value] if value and not all(isinstance(row, (list, tuple)) for row in value) else value
    for row in rows:
        for item in row:
            if not _is_button(item):
                raise CLIError(
                    "{}: {!r} is not a button: on the flag itself a string is a text button; "
                    "elsewhere bring a button with $call".format(flag, item))
    if not any(rows):
        raise CLIError("{} must hold at least one button, not {!r}".format(flag, value))
    try:
        TelegramClient.build_reply_markup(rows)
    except (AttributeError, TypeError, ValueError) as exc:
        # Telethon's own reason, e.g. "You cannot mix inline with normal buttons".
        raise CLIError("{}: {}".format(flag, exc)) from None
    return value


def _build_buttons(text, flag, annotation):
    """JSON rows of buttons: a string is a text button, an object is one of
    ``Button``'s constructors named by `type` with the rest as its arguments.
    An object with a `type` of ``clear`` or ``force_reply`` is a whole keyboard
    instead (``Button.clear()``/``Button.force_reply()``), like a reply markup
    brought with `$call`. The rows then go through ``_check_markup``."""
    if Button is None:  # pragma: no cover - covered once bootstrap runs
        raise CLIError("telethon is not installed; {} cannot be read".format(flag))
    try:
        rows = json.loads(text)
    except ValueError:
        rows = None
    if isinstance(rows, dict) and rows.get("type") in _KEYBOARD_TYPES and not _carries_payload(rows):
        return _constructed(flag, rows["type"], {key: item for key, item in rows.items() if key != "type"})
    # A single row may be written flat; a bare scalar (5, true) is no list at all.
    if isinstance(rows, list) and rows and not isinstance(rows[0], list):
        rows = [rows]
    if not isinstance(rows, list) or not all(isinstance(row, list) for row in rows):
        raise CLIError("{} must be JSON rows of buttons, not {!r}".format(flag, text))

    buttons = []
    for row in rows:
        built = []
        for item in row:
            if isinstance(item, str):
                built.append(Button.text(item))
            elif isinstance(item, dict) and item and set(item) <= {"$ref", "$call"}:
                built.append(materialize_payload(item))
            else:
                options = dict(item) if isinstance(item, dict) else {}
                kind = options.pop("type", None)
                if kind not in _BUTTON_TYPES:
                    raise CLIError(
                        "{}: each button is a string, or an object with a `type` of {} and its "
                        "arguments, not {!r}".format(flag, ", ".join(_BUTTON_TYPES), item))
                built.append(_constructed(flag, kind, options))
        buttons.append(built)
    return _check_markup(buttons, flag)


def _build_filter(text, flag, annotation):
    """A filter by class name, of the family the method's own parameter
    names: a messages filter for `messages`, a participants filter for `chats`
    (issue #37). Telethon takes the class or an instance of it."""
    classes, _alias = _family(_named("filter", annotation))
    candidate = (getattr(telethon_types, text, None) if text.isidentifier() else None) \
        if telethon_types is not None else None
    if inspect.isclass(candidate) and candidate in classes:
        return candidate
    raise CLIError("{} must be a filter class this method takes, not {!r}: one of {}".format(
        flag, text, ", ".join(kind.__name__ for kind in classes)))


def _build_bytes(text, flag, annotation):
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise CLIError("{} must be hex, as in 00ff, not {!r}".format(flag, text)) from None


# Parameters that take an object the CLI builds out of the flag itself: what
# the flag carries, and the builder.
OBJECT_BUILDERS = {
    "buttons": ("JSON rows of buttons, or a whole keyboard (`clear`, `force_reply`)", _build_buttons),
    "filter": ("a filter class name of this method's family: InputMessagesFilter* for `messages`, "
               "ChannelParticipants* for `chats`", _build_filter),
    "key": ("hex", _build_bytes),
    "iv": ("hex", _build_bytes),
}
# Parameters that take something a flag cannot carry; only `$ref`/`$call` in
# developer mode can bring it.
NOT_FROM_A_FLAG = {
    "callback": "a callable",
    "code_callback": "a callable",
    "email_code_callback": "a callable",
    "progress_callback": "a callable",
    "event": "a telethon.events builder",
}

# What a flag carries where its parameter's annotation does not say (issue
# #45): telethon annotates the download methods with `FileLike`, `OutFileLike`
# and `MessageLike`, which all read as text, although the input location casts
# from no text, the output is a path, and a message is an object or a file id.
# Keyed by method too: `file` is the input of `iter_download` and the output
# of the rest. The forms come from runtime, where the refusals show them too.
_BYTES_INSTEAD = (
    "; for the bytes instead of a file, give the type itself, "
    "'{\"$ref\": \"builtins.bytes\"}' (developer mode)")
FLAG_HINTS = {
    "download_file": {
        "input_location": (
            "the file location, which is never text (a path is not one): a $call of "
            "telethon.tl.types, such as '{}', or the Document or Photo itself. A file reference "
            "is bytes, so that form needs developer mode; without it, only a location without "
            "a reference can be given (README, \"Downloads\")".format(LOCATION_FORM)),
        "file": "the output path (an existing file is overwritten); omitted, the bytes are returned",
    },
    "iter_download": {
        "file": "the file location to read, like `download-file --input-location`; never text",
    },
    "download_media": {
        "message": (
            "the media to download: a Bot API file id, which needs no developer mode, or a "
            "$call of telethon.tl.types such as '{}' (developer mode: a file reference is "
            "bytes); a message id is not looked up".format(MEDIA_FORM)),
        "file": (
            "the output path or directory (an existing file is overwritten); omitted, the media "
            "is saved in the current directory under its own name" + _BYTES_INSTEAD),
    },
    "download_profile_photo": {
        "file": (
            "the output path or directory (an existing file is overwritten); omitted, the photo "
            "is saved in the current directory under the profile's name" + _BYTES_INSTEAD),
    },
}
# A parameter telethon annotates other than its documentation says, read as
# documented: `takeout`'s `max_file_size` is a size in bytes in the docstring
# and in the request, and `bool` in the signature (issue #48).
ANNOTATION_CORRECTIONS = {"max_file_size": int}


def flag_hint(parameter, annotation, method=None):
    """One line for `--help`: what the flag carries, or ``None`` when its name
    and the method's documentation say enough. ``method`` is the name of the
    Telethon method the parameter belongs to: ``FLAG_HINTS`` says what a
    parameter carries where its annotation does not."""
    override = FLAG_HINTS.get(method, {}).get(parameter)
    if override is not None:
        return override
    if parameter in OBJECT_BUILDERS:
        return OBJECT_BUILDERS[parameter][0]
    if parameter in NOT_FROM_A_FLAG:
        return "{}: only through $ref or $call in developer mode".format(NOT_FROM_A_FLAG[parameter])
    # `method` is the Telethon method behind the command: a parameter can mean
    # something else from one method to another.
    annotation = ANNOTATION_CORRECTIONS.get(parameter, _declared(parameter, annotation))
    if (method, parameter) in UNIX_TIME_PARAMETERS:
        carries = "Unix time in seconds, UTC"
    elif _checkable(parameter, annotation, method):
        carries = _takes(parameter, annotation, method) or None
    else:
        carries = _plain_forms(parameter, annotation) or None
    note = NO_EFFECT_FLAGS.get(parameter)
    if not note:
        return carries
    if carries and _NOT_CARRIED.format("") in carries:
        # Nothing to bring for a flag telethon does nothing with (issue #35).
        return note
    return "{}; {}".format(carries, note) if carries else note


# Parameters telethon 1.46.0 keeps without using them, and the one it keeps
# for itself (issue #35): `--help` says it next to what the flag carries, so
# a dead flag is not taken for a working one. They stay commands' flags, for
# the one-to-one coverage. tests/test_upstream_gaps.py holds each claim to
# the installed telethon.
NO_EFFECT_FLAGS = {
    "aggressive": "telethon 1.46.0 does nothing with it",
    "force_sms": "deprecated by telethon 1.46.0: the code is not sent as an SMS",
    "as_album": "telethon 1.46.0 does nothing with it",
    "allow_cache": "telethon 1.46.0 does nothing with it",
    "use_cache": "telethon 1.46.0 does nothing with it, whatever is given",
    "first_name": "for the sign-up, which telethon 1.46.0 refuses",
    "last_name": "for the sign-up, which telethon 1.46.0 refuses",
    "_retry_count": (
        "internal: telethon's own count of a re-requested code, not a retry setting; "
        "leave it out"
    ),
}


def _carries_payload(value):
    """Whether a decoded JSON container names a ``$ref``/``$call`` payload:
    those stay explicit objects whatever the parameter takes."""
    if isinstance(value, dict):
        return set(value) in ({"$ref"}, {"$call"})
    if isinstance(value, list):
        return any(_carries_payload(item) for item in value)
    return False


_SEQUENCE_ORIGINS = (
    list, collections.abc.Sequence, collections.abc.MutableSequence,
    collections.abc.Iterable,
)


def _sequence_annotation(annotation):
    """The typing node a JSON list should be read against, or ``None`` when
    the annotation admits no sequence (a list of files or captions, not a
    message text)."""
    if annotation is inspect.Parameter.empty:
        return None
    pending = [annotation]
    while pending:
        item = _resolve(pending.pop())
        origin = typing.get_origin(item)
        if origin in (typing.Callable, collections.abc.Callable):
            continue
        if origin in _SEQUENCE_ORIGINS:
            return item
        pending.extend(typing.get_args(item))
    return None


def _item_types(annotation):
    """The plain types of the items of a JSON list the annotation admits, or
    ``None`` when it admits no list of plain values (entities, a `$call`)."""
    args = typing.get_args(_sequence_annotation(annotation) or ())
    return scalar_types(args[0]) if args else None


def _parse_sequence(items, item_types, flag):
    """A JSON list whose items are plain values: each is of the list's own
    types, so a numeric-looking path stays a path (issue #31)."""
    if all(type(item) in item_types for item in items):
        return items
    raise CLIError("{} must be a list of {}, not {!r}".format(
        flag, " or ".join(_ITEM_WORDS[kind] for kind in (str, int, float) if kind in item_types), items))


# Parameters telethon uses as one type and does not annotate: read by name.
# `set_receive_updates` sets a flag from the value's truth, so the text
# "False" enabled updates where "false" disabled them (issue #38).
# ponytail: the "Arguments" section of a docstring is not parsed; add a row
# when another such parameter turns up.
UNANNOTATED_TYPES = {"receive_updates": bool}


def _declared(parameter, annotation):
    """The type a parameter is read against: its annotation, or the type
    telethon works with and does not write (``UNANNOTATED_TYPES``)."""
    if annotation is inspect.Parameter.empty:
        return UNANNOTATED_TYPES.get(parameter, annotation)
    return annotation


def parse_typed_value(value, annotation, flag, default=inspect.Parameter.empty):
    """Reads a flag's text as the parameter's annotation says.

    A JSON object, and a parameter whose annotation names no plain type (an
    entity, a message id), keep the JSON-or-text reading of ``parse_cli_value``.
    A text parameter keeps JSON-like text as the literal text: ``--message
    '{"a":1}'`` sends that text, and a list only parses where the annotation
    admits a sequence (files, captions, ids). A list only parses as a list:
    ``--ignored-ids`` takes a list of integers, and `7` is refused (issue #38).
    A ``$ref``/``$call`` payload stays an explicit object in every reading. For
    a plain type the value is of that type or the text itself, never of
    another JSON type: ``--message 12345`` is the text "12345", where it used
    to be the number, and a numeric-looking file stays a path. A parameter of
    ``OBJECT_BUILDERS`` gets its object built from the flag, unless the object
    is an explicit ``$ref``/``$call`` payload, which materializes like on any
    other parameter; one of ``NOT_FROM_A_FLAG`` is refused as text.
    ``default`` is the parameter's Python default. An explicit ``null`` keeps
    one contract for every flag (issue #38): a text parameter keeps the word
    (``--message null``, a file named null) unless its type is optional; a
    parameter that takes no text reads it as "not set" where the default is
    ``None`` or the type allows it (``--limit null`` is telethon's own "no
    limit", issue #30; ``--code-callback null`` is no callback); any other
    refuses it.
    """
    parameter = flag[len("--"):].replace("-", "_")
    annotation = ANNOTATION_CORRECTIONS.get(parameter, _declared(parameter, annotation))
    builder = OBJECT_BUILDERS.get(parameter, (None, None))[1]
    allowed = _scalars(parameter, annotation)
    items = _item_types(annotation)
    try:
        decoded = json.loads(value)
    except ValueError:
        decoded = _NOT_JSON
    if builder is not None and decoded is None and (default is None or _admits_none(annotation)):
        # `--buttons null` is `build_reply_markup(None)`: the parameter's own None.
        return None
    if builder is not None and not (isinstance(decoded, dict) and _carries_payload(decoded)):
        # The flag's own object format (JSON rows of buttons, a filter class
        # name, hex) — unless the object is an explicit $ref/$call payload,
        # which materializes like on any other parameter. A list stays here:
        # `_build_buttons` reads button-level $ref/$call itself.
        return builder(value, flag, annotation)
    if isinstance(decoded, (dict, list)):
        if _carries_payload(decoded) or (allowed is None and items is None):
            # An explicit $ref/$call payload, or the JSON-or-text reading of
            # an annotation that does not settle the type ($ref, $call,
            # entity objects).
            return parse_cli_value(value)
        if isinstance(decoded, list) and items is not None:
            return _parse_sequence(decoded, items, flag)
        if allowed and str in allowed:
            # JSON-like text is the literal text, not an object to send.
            return value
        raise CLIError("{} must be {}, not {!r}".format(flag, _plain_forms(parameter, annotation), value))
    if allowed is None:
        if decoded is None and default is None:
            # The parameter's Python default is None, and it takes no text:
            # `--code-callback null` is "not set", like omitting the flag.
            return None
        if parameter in NOT_FROM_A_FLAG:
            raise CLIError(
                "{} takes {}, which a flag cannot carry: bring it with $ref or $call in "
                "developer mode".format(flag, NOT_FROM_A_FLAG[parameter]))
        if items is None:
            return parse_cli_value(value)
        # A list is all the parameter takes: `--ignored-ids 7` is not one.
        raise CLIError("{} must be {}, not {!r}".format(flag, _plain_forms(parameter, annotation), value))
    if decoded is not _NOT_JSON and type(decoded) in allowed:
        return decoded
    if decoded is None and default is None and str not in allowed:
        # The parameter's Python default is None, and it takes no text:
        # `--limit null` asks for it. A parameter that takes text keeps the
        # word (a file named null is a file, issue #31).
        return None
    if bool in allowed:
        lowered = value.lower()
        if lowered in ("true", "1"):
            return True
        if lowered in ("false", "0"):
            return False
    elif str in allowed:
        return value
    raise CLIError("{} must be {}, not {!r}".format(flag, _describe_types(allowed), value))


def _admits_none(annotation):
    return any(leaf is type(None) for leaf in _leaves(annotation))


def _leaves(annotation):
    """The resolved leaves of an annotation: its classes, or ``_CALLABLE`` for
    a callable form. Through a union, a sequence, and ``Type[X]``, which also
    takes X as a class."""
    node = _resolve(annotation)
    origin = typing.get_origin(node)
    if origin is typing.Union:
        for arg in typing.get_args(node):
            yield from _leaves(arg)
    elif origin in _SEQUENCE_ORIGINS or origin is type:
        for arg in typing.get_args(node)[:1]:
            yield from _leaves(arg)
    elif origin in (typing.Callable, collections.abc.Callable):
        yield _CALLABLE
    else:
        yield node


_CALLABLE = object()
_CHECKABLE_KINDS = frozenset({"plain", "callable", "type", "builder", "tl", "none"})


def _kind(leaf):
    if leaf is type(None):
        return "none"
    if leaf in _PLAIN_TYPES:
        return "plain"
    if leaf is _CALLABLE:
        return "callable"
    if leaf is type:
        return "type"
    if isinstance(leaf, type) and leaf is not typing.Any:
        if TLObject is not None and issubclass(leaf, TLObject):
            return "tl"
        if EventBuilder is not None and issubclass(leaf, EventBuilder):
            return "builder"
    return "other"


def _named(parameter, annotation):
    """The annotation naming the parameter's TL family: the method's own, or
    the family its request takes (``REQUEST_FAMILIES``)."""
    if parameter in REQUEST_FAMILIES and telethon_types is not None:
        return getattr(telethon_types, REQUEST_FAMILIES[parameter])
    return annotation


def _checkable(parameter, annotation, method=None):
    """Whether telethon's annotation says exactly what the parameter takes,
    so that a value of another kind is refused by it. Every leaf is then a
    plain type, a TL class, a callable, a class or an event builder, and not
    both plain types and TL classes (``MessageIDLike``: an id or a Message).
    Loose is everything else — a file (telethon also takes a path), a date, no
    annotation — and what telethon resolves itself though it annotates a TL
    class (``RESOLVED_BY_TELETHON``)."""
    if (method, parameter) in RESOLVED_BY_TELETHON:
        return False
    kinds = {_kind(leaf) for leaf in _leaves(_named(parameter, annotation))}
    return bool(kinds) and kinds <= _CHECKABLE_KINDS and not {"plain", "tl"} <= kinds


@functools.lru_cache(maxsize=1)
def _families():
    """The ``Type…`` families of ``telethon.tl.types``, by their members: the
    name a TL request gives to the classes a parameter may take
    (``TypeInputReplyTo``, ``TypeMessagesFilter``)."""
    if telethon_types is None:  # pragma: no cover - covered once bootstrap runs
        return {}
    return {typing.get_args(value) or (value,): name
            for name, value in vars(telethon_types).items() if name.startswith("Type")}


def _family(annotation):
    """The TL classes an annotation names, in telethon's order, and the
    ``Type…`` name ``telethon.tl.types`` gives them, if any."""
    classes = []
    for leaf in _leaves(annotation):
        if _kind(leaf) == "tl" and leaf not in classes:
            classes.append(leaf)
    return tuple(classes), _families().get(tuple(classes))


def _depth(annotation):
    """How many lists deep the annotation goes: one list, or one list per file."""
    node = _resolve(annotation)
    origin = typing.get_origin(node)
    if origin is typing.Union:
        return max((_depth(arg) for arg in typing.get_args(node)), default=0)
    if origin in _SEQUENCE_ORIGINS:
        args = typing.get_args(node)
        return 1 + (_depth(args[0]) if args else 0)
    return 0


def _object_takes(annotation, nested=False):
    """A TL family, and the working `$call` the CLI suggests for it. For a
    family that also comes as one list per file of an album — the annotation
    says so (``send_file``), or ``NESTED_FORMS`` does — both forms are named,
    with a `$call` for each."""
    classes, alias = _family(annotation)
    name = alias or " or ".join(kind.__name__ for kind in classes)
    example = CALL_EXAMPLES.get(alias)
    hint = _OBJECT_SHAPES[max(_depth(annotation), 2 if nested else 0)].format(name)
    hint += (", brought with $call as in " + example) if example else ", brought with $call"
    if nested or _depth(annotation) >= 2:
        hint += "; or one list per file of an album" + (", as in [" + example + "]" if example else "")
    return hint


def _plain_forms(parameter, annotation):
    """The plain values a parameter takes, and the list of them, in a phrase."""
    forms = []
    word = _describe_types(_scalars(parameter, annotation) or set())
    if word:
        forms.append(word)
    items = _item_types(annotation)
    if items is not None:
        forms.append("a list of " + " or ".join(
            _ITEM_WORDS[kind] for kind in (str, int, float) if kind in items))
    return " or ".join(forms)


def _takes(parameter, annotation, method=None):
    """What a checkable parameter takes, in a phrase for `--help` and for a
    refusal."""
    forms = [_plain_forms(parameter, annotation)]
    kinds = {_kind(leaf) for leaf in _leaves(_named(parameter, annotation))}
    if "tl" in kinds:
        forms.append(_object_takes(_named(parameter, annotation), (method, parameter) in NESTED_FORMS))
    for kind, name in (("callable", "a callable"), ("builder", "a telethon.events builder"), ("type", "a class")):
        if kind in kinds:
            forms.append(_NOT_CARRIED.format(name))
    return " or ".join(form for form in forms if form)


def _fits_class(annotation, value):
    """Whether the class ``value`` is one the annotation names."""
    node = _resolve(annotation)
    if typing.get_origin(node) is typing.Union:
        return any(_fits_class(arg, value) for arg in typing.get_args(node))
    if not inspect.isclass(value) or not isinstance(node, type) or node is typing.Any:
        return False
    return issubclass(value, node)


def _fits(annotation, value, classes=False):
    """Whether ``value`` is what the annotation says a parameter takes.
    ``classes`` admits a class where an instance is named (telethon
    instantiates a filter itself)."""
    node = _resolve(annotation)
    origin = typing.get_origin(node)
    if origin is typing.Union:
        return any(_fits(arg, value, classes) for arg in typing.get_args(node))
    if origin in _SEQUENCE_ORIGINS:
        args = typing.get_args(node)
        return isinstance(value, (list, tuple)) and (not args or all(
            _fits(args[0], item, classes) for item in value))
    if origin in (typing.Callable, collections.abc.Callable):
        return callable(value)
    if origin is type:
        args = typing.get_args(node)
        return bool(args) and _fits_class(args[0], value)
    if node is type(None):
        return value is None
    if node is type:
        return inspect.isclass(value)
    if node is float:
        return type(value) in (int, float)
    if node in _PLAIN_TYPES:
        return type(value) is node
    if not isinstance(node, type) or node is typing.Any:
        return True
    if inspect.isclass(value) and (classes or (EventBuilder is not None and issubclass(node, EventBuilder))):
        return _fits_class(node, value)
    return isinstance(value, node)


def one_list_per_file(value):
    """Whether ``value`` is a non-empty list of lists: the form telethon reads
    as one list per file of an album (``send_file`` wraps a flat list instead)."""
    return isinstance(value, list) and bool(value) and all(isinstance(row, list) for row in value)


def check_argument(parameter, value, method=None):
    """Before a client exists: ``value``, as bound for ``parameter``, against
    what the parameter takes (issues #38 #39 #40). A JSON container where none
    belongs, a count with a fraction, a plain value where the parameter takes
    a TL object, a callable or a class, is a ``CLIError`` naming the flag. A
    plain value of another plain kind is left to telethon's own reading (a
    phone number as an integer), as is ``None`` and everything a loose
    annotation does not settle."""
    flag = "--{}".format(parameter.name.replace("_", "-"))
    if parameter.name in NO_EFFECT_FLAGS:
        return  # telethon does nothing with it, whatever is given (issue #35)
    if parameter.name == "buttons":
        return _check_markup(value, flag)
    annotation = ANNOTATION_CORRECTIONS.get(parameter.name, _declared(parameter.name, parameter.annotation))
    if value is None or not _checkable(parameter.name, annotation, method):
        return
    if parameter.name in WHOLE_NUMBERS and type(value) is not int:
        raise CLIError("{} must be an integer, not {!r}".format(flag, value))
    fitted = value
    if (method, parameter.name) in NESTED_FORMS and one_list_per_file(value):
        # One list per file of an album: what `send_file` takes, and what
        # `send_message` hands on to it. Whether this call is an album at all
        # is for `runtime` to say, by the branch.
        fitted = [item for row in value for item in row]
    if _fits(_named(parameter.name, annotation), fitted, parameter.name in CLASS_OR_INSTANCE):
        return
    if scalar_types(annotation) and not isinstance(value, (dict, list)):
        return
    raise CLIError("{} must be {}, not {!r}".format(flag, _takes(parameter.name, annotation, method), value))


def check_arguments(signature, args, kwargs, method=None):
    """``check_argument`` for every argument of a call, from flags or from
    ``--args-json``/``--kwargs-json`` alike. A call that does not bind is left
    to the check that binds it for good."""
    try:
        bound = signature.bind_partial(*args, **kwargs)
    except TypeError:
        return
    for name, value in bound.arguments.items():
        if name not in ("self", "cls"):
            check_argument(signature.parameters[name], value, method)


def _public_attributes(value):
    """The public attributes of ``value``: what Telethon attaches to a result
    besides the list or the dictionary it gives of itself (``TotalList.total``,
    the cursor of ``InlineResults``, a user's ``participant``)."""
    return {
        name: item
        for name, item in getattr(value, "__dict__", {}).items()
        if not name.startswith("_")
    }


def _public_properties(value):
    """The public properties of ``value``'s classes, read. One that raises
    without what a living program would provide says nothing here."""
    properties = {}
    for cls in reversed(type(value).__mro__):
        for name, member in vars(cls).items():
            if isinstance(member, property) and not name.startswith("_"):
                properties[name] = member

    fields = {}
    for name in properties:
        try:
            fields[name] = getattr(value, name)
        except Exception:
            pass
    return fields


def _with_attached(value, rendered, full):
    """``rendered``, the dictionary an object gives of itself, with what else
    it carries: its public attributes, where the dictionary has no such key
    and the attribute is set. (A TL field a dictionary leaves out because it
    is `None` is not something carried; it stays out.)"""
    if not (full and isinstance(rendered, dict)):
        return rendered
    for name, item in _public_attributes(value).items():
        if item is not None:
            rendered.setdefault(name, serialize_result(item, full))
    return rendered


def _serialize_iterable(value, full):
    if isinstance(value, dict):
        return {str(key): serialize_result(item, full) for key, item in value.items()}

    if isinstance(value, (list, tuple, set)):
        items = [serialize_result(item, full) for item in value]
        # A list Telethon attached something to: a page with its `total`, the
        # inline results with their cursor. The items, then what it carries.
        attached = _public_attributes(value) if full and type(value) is not list else {}
        return {**serialize_result(attached, full), "items": items} if attached else items

    return None


def _serialize_instance(value, full):
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        return _with_attached(value, serialize_result(to_dict(), full), full)

    if callable(value):
        module = getattr(value, "__module__", None) or type(value).__module__
        qualname = getattr(value, "__qualname__", type(value).__qualname__)
        return {"__callable__": "{}.{}".format(module, qualname)}

    if hasattr(value, "__dict__"):
        attributes = serialize_result(vars(value), full)
        if full:
            # An object with no dictionary of its own is told by its public
            # self: the computed permissions of `get-permissions`, for one.
            for name, item in _public_properties(value).items():
                attributes.setdefault(name, serialize_result(item, full))
        return {
            "__class__": "{}.{}".format(type(value).__module__, type(value).__qualname__),
            "attributes": attributes,
        }

    return str(value)


def serialize_result(value, full=False):
    """The JSON-compatible form of ``value``. ``full`` adds what Telethon
    carries outside the list or the dictionary a result gives of itself
    (issue #46): a list Telethon attached something to becomes
    ``{"items": [...], "total": 42}`` — the total Telethon reported, ``null``
    when it reported none, never the length of the list — and an object gets
    the public attributes and properties its own dictionary lacks. A client
    among them stays the ``__callable__`` marker it is without ``full``; its
    internals are never rendered."""
    if dataclasses.is_dataclass(value):
        return serialize_result(dataclasses.asdict(value), full)

    if value is None or isinstance(value, (bool, int, float, str)):
        return value

    if isinstance(value, (bytes, bytearray, memoryview)):
        # Bytes-like: telethon's `iter_download` yields `memoryview` outside
        # its direct branch, where it used to end as `<memory at 0x…>` (issue #44).
        return {"__type__": "bytes", "hex": bytes(value).hex()}

    if isinstance(value, Path):
        return str(value)

    if TLObject and isinstance(value, TLObject):
        return _with_attached(value, serialize_result(value.to_dict(), full), full)

    iterable = _serialize_iterable(value, full)
    if iterable is not None:
        return iterable

    return _serialize_instance(value, full)


def json_line(value):
    """``value`` as one line of JSON (``--output jsonl``)."""
    return json.dumps(serialize_result(value), ensure_ascii=False)


def render_output(value, output_format):
    if output_format == "jsonl":
        # One JSON document per line: each item of a list on its own.
        if isinstance(value, (list, tuple)):
            return "\n".join(json_line(item) for item in value)
        return json_line(value)

    rendered = serialize_result(value, full=output_format == "full")
    if output_format == "json" or not isinstance(rendered, str):
        return json.dumps(rendered, indent=2, sort_keys=True, ensure_ascii=False)
    return rendered
