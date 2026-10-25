"""Minimal TL schema parser and code generator for schema-drift patches.

Temporary bridge (issue #1): generates deserialization-only classes
(``from_reader``/``to_dict``) for constructors missing from the installed
telethon. Sending patched objects back is not supported. Pure stdlib, no
telethon imports here so tests can exercise parsing offline.
"""
import re
import zlib
from dataclasses import dataclass
from typing import List, Optional, Tuple


class TlGenError(Exception):
    """Raised for TL constructs the temporary bridge cannot generate."""


@dataclass(frozen=True)
class TlArg:
    name: str
    type_text: str
    flag_var: Optional[str] = None
    flag_index: Optional[int] = None


@dataclass(frozen=True)
class TlConstructor:
    name: str
    constructor_id: int
    args: List[TlArg]
    result: str


_LAYER_RE = re.compile(r"//\s*LAYER\s+(\d+)")
_ENTRY_RE = re.compile(r"^([\w.]+)#([0-9a-fA-F]{8})(?:\s+(.+?))?\s*=\s*([\w.<>!]+);\s*$")
_ARG_RE = re.compile(r"^(\w+):(.+)$")
_FLAG_PREDICATE_RE = re.compile(r"^(\w+)\.(\d+)\?(.+)$")

# reader call per primitive TL type; anything else capitalized is an object
_PRIMITIVE_READS = {
    "#": "read_int()",
    "int": "read_int()",
    "long": "read_long()",
    "int128": "read_large_int(bits=128)",
    "int256": "read_large_int(bits=256)",
    "double": "read_double()",
    "string": "tgread_string()",
    "Bool": "tgread_bool()",
    "bytes": "tgread_bytes()",
    "date": "tgread_date()",
}


def parse_layer(text):
    match = _LAYER_RE.search(text)
    return int(match.group(1)) if match else None


def parse_schema(text):
    """Returns (layer, constructors, skipped).

    Lines the minimal grammar cannot match — or that match but carry an
    argument the bridge cannot generate — are returned in ``skipped`` as
    ``(line_snippet, reason)`` instead of being raised or dropped silently.
    Entries after ---functions--- are excluded from ``constructors``.
    """
    layer = parse_layer(text)
    constructors = []
    skipped = []
    in_functions = False
    for raw_line in text.splitlines():
        line = raw_line.split("//", 1)[0].strip()
        if not line:
            continue
        if line.startswith("---"):
            in_functions = line == "---functions---"
            continue
        if in_functions:
            continue
        match = _ENTRY_RE.match(line)
        if not match:
            skipped.append((line[:60], "cannot parse line"))
            continue
        name, hex_id, arg_text, result = match.groups()
        try:
            args = [_parse_arg(chunk) for chunk in arg_text.split()] if arg_text else []
        except TlGenError as exc:
            skipped.append((name, str(exc)))
            continue
        constructors.append(TlConstructor(
            name=name,
            constructor_id=int(hex_id, 16),
            args=args,
            result=result,
        ))
    return layer, constructors, skipped


def _parse_arg(chunk):
    match = _ARG_RE.match(chunk)
    if not match:
        raise TlGenError("Cannot parse argument '{}'".format(chunk))
    name, type_text = match.groups()
    flag_var = None
    flag_index = None
    predicate = _FLAG_PREDICATE_RE.match(type_text)
    if predicate:
        flag_var, flag_index, type_text = (
            predicate.group(1),
            int(predicate.group(2)),
            predicate.group(3),
        )
    return TlArg(name=name, type_text=type_text, flag_var=flag_var, flag_index=flag_index)


def _read_expr(type_text):
    """Single Python expression reading one value of ``type_text`` from ``reader``."""
    if type_text in _PRIMITIVE_READS:
        return "reader.{}".format(_PRIMITIVE_READS[type_text])
    if type_text == "true":
        raise TlGenError("'true' is only valid under a flag predicate")
    if type_text.startswith("Vector<") and type_text.endswith(">"):
        inner = type_text[len("Vector<"):-1]
        if inner.startswith("Vector<"):
            raise TlGenError("Nested '{}' is not supported".format(type_text))
        return "_read_vector(reader, lambda: {})".format(_read_expr(inner))
    if type_text[:1].isupper():
        return "reader.tgread_object()"
    raise TlGenError("Unsupported TL type '{}'".format(type_text))


def _class_name(tl_name):
    return tl_name.replace(".", "_")


def _emit_class(ctor):
    for arg in ctor.args:
        if arg.name == "self" or not arg.name.isidentifier():
            raise TlGenError("Unsupported argument name '{}'".format(arg.name))

    flag_vars = [arg.name for arg in ctor.args if arg.type_text == "#"]
    lines = []
    lines.append("class {}(TLObject):".format(_class_name(ctor.name)))
    lines.append("    CONSTRUCTOR_ID = 0x{:08x}".format(ctor.constructor_id))
    lines.append("    SUBCLASS_OF_ID = 0x{:08x}".format(zlib.crc32(ctor.result.encode("ascii"))))
    lines.append("")
    lines.append("    def __init__(self, **kwargs):")
    for arg in ctor.args:
        lines.append("        self.{} = kwargs.get('{}')".format(arg.name, arg.name))
    lines.append("")
    lines.append("    def to_dict(self):")
    lines.append("        return {")
    lines.append("            '_': '{}',".format(ctor.name))
    for arg in ctor.args:
        lines.append("            '{}': self.{},".format(arg.name, arg.name))
    lines.append("        }")
    lines.append("")
    lines.append("    @classmethod")
    lines.append("    def from_reader(cls, reader):")
    lines.append("        values = {}")
    for arg in ctor.args:
        if arg.type_text == "#":
            lines.append("        values['{name}'] = reader.read_int()".format(name=arg.name))
            continue
        if arg.type_text == "true":
            if arg.flag_var is None:
                raise TlGenError("'true' argument '{}' without a flag predicate".format(arg.name))
            lines.append(
                "        values['{name}'] = bool(values['{var}'] & (1 << {bit}))".format(
                    name=arg.name, var=arg.flag_var, bit=arg.flag_index))
            continue
        expr = _read_expr(arg.type_text)
        if arg.flag_var is not None:
            if arg.flag_var not in flag_vars:
                raise TlGenError(
                    "Predicate on unknown flags variable '{}'".format(arg.flag_var))
            expr = "{expr} if values['{var}'] & (1 << {bit}) else None".format(
                expr=expr, var=arg.flag_var, bit=arg.flag_index)
        lines.append("        values['{name}'] = {expr}".format(name=arg.name, expr=expr))
    lines.append("        return cls(**values)")
    return "\n".join(lines)


def emit_module(constructors, source_layer, installed_layer, source_name):
    """Returns (source_text, emitted, skipped).

    ``emitted`` is a list of (name, constructor_id); ``skipped`` a list of
    (name, reason) for constructors the bridge cannot generate.
    """
    header_doc = "\n".join([
        '"""Temporary TL schema override generated by `telethon-cli schema patch`.',
        "",
        "Read-only deserialization bridge for constructors missing from the",
        "installed telethon (bundled layer {installed}, source '{source}' layer {source_layer}).",
        "Sending patched objects is not supported. Delete this file to undo,",
        "and re-run `schema patch` after upgrading telethon.",
        '"""',
    ]).format(installed=installed_layer, source=source_name, source_layer=source_layer)

    body = [
        header_doc,
        "",
        "PATCH_INSTALLED_LAYER = {!r}".format(installed_layer),
        "",
        "from telethon.tl.tlobject import TLObject",
        "",
        "",
        "def _read_vector(reader, read_item):",
        "    reader.read_int()  # Vector constructor id",
        "    return [read_item() for _ in range(reader.read_int())]",
        "",
        "",
    ]

    emitted = []
    skipped = []
    classes = []
    registration = []
    for ctor in constructors:
        try:
            classes.append(_emit_class(ctor))
        except TlGenError as exc:
            skipped.append((ctor.name, str(exc)))
            continue
        emitted.append((ctor.name, ctor.constructor_id))
        registration.append("        0x{:08x}: {},".format(
            ctor.constructor_id, _class_name(ctor.name)))

    apply_block = [
        "def apply():",
        "    import telethon.tl.alltlobjects as _all",
        "    _all.tlobjects.update({",
    ]
    apply_block.extend(registration)
    apply_block.append("    })")

    source = "\n".join(body + classes + [""] + apply_block)
    return source, emitted, skipped
