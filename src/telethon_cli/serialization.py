import collections.abc
import dataclasses
import inspect
import json
from pathlib import Path
import typing

from .errors import CLIError
from .resolver import import_dotted_path
from .runtime import refuse_client
from .settings import ensure_developer_mode_enabled

try:
    from telethon.tl.tlobject import TLObject
except ImportError:  # pragma: no cover - covered once bootstrap runs
    TLObject = None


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


def materialize_payload(value):
    if isinstance(value, list):
        return [materialize_payload(item) for item in value]

    if isinstance(value, dict):
        if set(value) == {"$ref"}:
            ensure_developer_mode_enabled("JSON $ref materialization")
            return import_dotted_path(value["$ref"], project_only=False)
        if set(value) == {"$call"}:
            ensure_developer_mode_enabled("JSON $call materialization")
            return _call_from_spec(value["$call"])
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


def _resolve(annotation):
    """telethon annotates with names it never evaluates (``hints.MessageLike``):
    those stand for what ``telethon.hints`` defines."""
    if isinstance(annotation, typing.ForwardRef):
        annotation = getattr(annotation, "__forward_arg__", None)
    if isinstance(annotation, str) and annotation.startswith("hints.") and telethon_hints is not None:
        return getattr(telethon_hints, annotation[len("hints."):], annotation)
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


def parse_typed_value(value, annotation, flag):
    """Reads a flag's text as the parameter's annotation says.

    A JSON object or list, and a parameter whose annotation names no plain type
    (an entity, a message id, a file), keep the JSON-or-text reading of
    ``parse_cli_value``. For a plain type the value is of that type or the text
    itself, never of another JSON type: ``--message 12345`` is the text "12345",
    where it used to be the number.
    """
    allowed = scalar_types(annotation)
    try:
        decoded = json.loads(value)
    except ValueError:
        decoded = _NOT_JSON
    if isinstance(decoded, (dict, list)) or allowed is None:
        return parse_cli_value(value)
    if decoded is not _NOT_JSON and type(decoded) in allowed:
        return decoded
    if bool in allowed:
        lowered = value.lower()
        if lowered in ("true", "1"):
            return True
        if lowered in ("false", "0"):
            return False
    elif str in allowed:
        return value
    raise CLIError("{} must be {}, not {!r}".format(flag, _describe_types(allowed), value))


def _serialize_iterable(value):
    if isinstance(value, dict):
        return {str(key): serialize_result(item) for key, item in value.items()}

    if isinstance(value, (list, tuple, set)):
        return [serialize_result(item) for item in value]

    return None


def _serialize_instance(value):
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        return serialize_result(to_dict())

    if callable(value):
        module = getattr(value, "__module__", None) or type(value).__module__
        qualname = getattr(value, "__qualname__", type(value).__qualname__)
        return {"__callable__": "{}.{}".format(module, qualname)}

    if hasattr(value, "__dict__"):
        return {
            "__class__": "{}.{}".format(type(value).__module__, type(value).__qualname__),
            "attributes": serialize_result(vars(value)),
        }

    return str(value)


def serialize_result(value):
    if dataclasses.is_dataclass(value):
        return serialize_result(dataclasses.asdict(value))

    if value is None or isinstance(value, (bool, int, float, str)):
        return value

    if isinstance(value, bytes):
        return {"__type__": "bytes", "hex": value.hex()}

    if isinstance(value, Path):
        return str(value)

    if TLObject and isinstance(value, TLObject):
        return serialize_result(value.to_dict())

    iterable = _serialize_iterable(value)
    if iterable is not None:
        return iterable

    return _serialize_instance(value)


def render_output(value, output_format):
    rendered = serialize_result(value)
    if output_format == "json":
        return json.dumps(rendered, indent=2, sort_keys=True, ensure_ascii=False)
    if isinstance(rendered, str):
        return rendered
    return json.dumps(rendered, indent=2, sort_keys=True, ensure_ascii=False)
