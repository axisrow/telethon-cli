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


@functools.lru_cache(maxsize=None)
def _read_annotation(text):
    """Telethon's own composite annotation strings, read once (issue #31:
    ``typing.Union[hints.FileLike, typing.Sequence[hints.FileLike]]`` used to
    stay a string, and the flag kept the JSON-or-text reading, so a number
    became a file). Only telethon's own names appear in such a string
    (``typing``, ``hints``, ``types``); one that does not resolve keeps the
    JSON-or-text reading."""
    if telethon_hints is None:  # pragma: no cover - covered once bootstrap runs
        return text
    try:
        return eval(text, {"typing": typing, "hints": telethon_hints,
                           "types": telethon_types})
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
    """The value types a flag may take by its parameter's annotation, or
    ``None`` when the annotation does not settle it and the value keeps the
    JSON-or-text reading: an object, no annotation, or text next to a number
    (``EntityLike``, where a number is an id and text is a name).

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
        elif typing.get_origin(item) not in (typing.Callable, collections.abc.Callable):
            # A callable's own types are not values the flag may take.
            pending.extend(typing.get_args(item))

    if float in found:
        found.add(int)
    if not found - {type(None)} or (str in found and int in found):
        return None
    return found


def _describe_types(allowed):
    kinds = [kind for kind in (bool, int, float, str) if kind in allowed]
    if int in allowed and float in allowed:
        kinds.remove(int)
    return " or ".join(_TYPE_WORDS[kind] for kind in kinds)


_UNBUILT = object()
# The constructors of a button, by the `type` of its JSON object.
_BUTTON_TYPES = (
    "text", "inline", "url", "switch_inline", "auth",
    "request_phone", "request_location", "request_poll", "game", "buy",
)
_FILTER_PREFIXES = ("ChannelParticipants", "InputMessagesFilter")


def _build_buttons(text, flag):
    """JSON rows of buttons: a string is a text button, an object is one of
    ``Button``'s constructors named by ``type`` with the rest as its arguments."""
    if Button is None:  # pragma: no cover - covered once bootstrap runs
        raise CLIError("telethon is not installed; {} cannot be read".format(flag))
    try:
        rows = json.loads(text)
    except ValueError:
        rows = None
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
                continue
            options = dict(item) if isinstance(item, dict) else None
            if options is not None and set(options) <= {"$ref", "$call"}:
                built.append(materialize_payload(options))
                continue
            kind = options.pop("type", None) if options is not None else None
            if kind not in _BUTTON_TYPES:
                raise CLIError(
                    "{}: each button is a string, or an object with a `type` of {} and its "
                    "arguments, not {!r}".format(flag, ", ".join(_BUTTON_TYPES), item))
            try:
                built.append(getattr(Button, kind)(**options))
            except (AttributeError, TypeError, ValueError) as exc:
                # The arguments are the user's: whatever telethon rejects them with.
                raise CLIError("{}: the {!r} button takes other arguments ({})".format(
                    flag, kind, exc)) from None
        buttons.append(built)
    return buttons


def _build_filter(text, flag):
    """A filter by class name: telethon takes the class or an instance of it."""
    if telethon_types is not None and text.isidentifier():
        candidate = getattr(telethon_types, text, None)
        if inspect.isclass(candidate) and text.startswith(_FILTER_PREFIXES):
            return candidate
    names = [] if telethon_types is None else sorted(
        name for name in dir(telethon_types) if name.startswith(_FILTER_PREFIXES))
    raise CLIError(
        "{} must be a filter class of telethon.tl.types, not {!r}: one of {}".format(
            flag, text, ", ".join(names)))


def _build_bytes(text, flag):
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise CLIError("{} must be hex, as in 00ff, not {!r}".format(flag, text)) from None


# Parameters that take an object the CLI builds out of the flag itself: what
# the flag carries, and the builder.
OBJECT_BUILDERS = {
    "buttons": ("JSON rows of buttons", _build_buttons),
    "filter": ("a filter class name", _build_filter),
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
    allowed = scalar_types(ANNOTATION_CORRECTIONS.get(parameter, annotation))
    if allowed is None:
        carries = None
    elif bool in allowed:
        carries = "true or false"
    elif str in allowed:
        carries = "text"
    else:
        carries = "a number" if float in allowed else "an integer"
    note = NO_EFFECT_FLAGS.get(parameter)
    if not note:
        return carries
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


def _parse_sequence(items, annotation, flag):
    """A JSON list the annotation admits: each item is read by the sequence's
    own annotation, so a numeric-looking path stays a path (issue #31)."""
    args = typing.get_args(_sequence_annotation(annotation))
    element = typing.Union[args] if args else inspect.Parameter.empty
    return [parse_typed_value(json.dumps(item), element, flag) for item in items]


def parse_typed_value(value, annotation, flag, default=inspect.Parameter.empty):
    """Reads a flag's text as the parameter's annotation says.

    A JSON object, and a parameter whose annotation names no plain type (an
    entity, a message id), keep the JSON-or-text reading of ``parse_cli_value``.
    A text parameter keeps JSON-like text as the literal text: ``--message
    '{"a":1}'`` sends that text, and a list only parses where the annotation
    admits a sequence (files, captions, ids). A ``$ref``/``$call`` payload
    stays an explicit object in every reading. For a plain type the value is
    of that type or the text itself, never of another JSON type: ``--message
    12345`` is the text "12345", where it used to be the number, and a
    numeric-looking file stays a path. A parameter of ``OBJECT_BUILDERS`` gets
    its object built from the flag, unless the object is an explicit
    ``$ref``/``$call`` payload, which materializes like on any other
    parameter; one of ``NOT_FROM_A_FLAG`` is refused as text. ``default`` is
    the parameter's Python default: an explicit ``null`` is refused unless
    it is ``None``, where ``--limit null`` asks for telethon's own default of
    "no limit" (issue #30).
    """
    parameter = flag[len("--"):].replace("-", "_")
    builder = OBJECT_BUILDERS.get(parameter, (None, None))[1]
    allowed = scalar_types(ANNOTATION_CORRECTIONS.get(parameter, annotation))
    try:
        decoded = json.loads(value)
    except ValueError:
        decoded = _NOT_JSON
    if builder is not None and not (isinstance(decoded, dict) and _carries_payload(decoded)):
        # The flag's own object format (JSON rows of buttons, a filter class
        # name, hex) — unless the object is an explicit $ref/$call payload,
        # which materializes like on any other parameter. A list stays here:
        # `_build_buttons` reads row-level $ref/$call itself.
        return builder(value, flag)
    if isinstance(decoded, (dict, list)):
        if _carries_payload(decoded) or allowed is None:
            # An explicit $ref/$call payload, or the JSON-or-text reading of
            # an annotation that does not settle the type ($ref, $call,
            # entity objects).
            return parse_cli_value(value)
        if isinstance(decoded, list) and _sequence_annotation(annotation) is not None:
            return _parse_sequence(decoded, annotation, flag)
        if str in allowed:
            # JSON-like text is the literal text, not an object to send.
            return value
        raise CLIError("{} must be {}, not {!r}".format(flag, _describe_types(allowed), value))
    if allowed is None:
        if parameter in NOT_FROM_A_FLAG:
            raise CLIError(
                "{} takes {}, which a flag cannot carry: bring it with $ref or $call in "
                "developer mode".format(flag, NOT_FROM_A_FLAG[parameter]))
        return parse_cli_value(value)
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
