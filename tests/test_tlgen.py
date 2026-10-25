import struct
import zlib

import pytest

from telethon_cli.tlgen import TlGenError, emit_module, parse_layer, parse_schema


SCHEMA = """
// LAYER 229

polyfill.simple#1234abc1 id:long = Simple;
polyfill.rich#05e2c3d9 flags:# id:long title:flags.0?string tags:flags.3?Vector<string> score:flags.1?double alive:flags.2?true = Rich;
---functions---
polyfill.do#c0ffee01 id:long = Simple;
"""


def _tg_string(value):
    data = value.encode("utf-8")
    return bytes([len(data)]) + data + b"\x00" * (-(len(data) + 1) % 4)


def _packed_reader(payload):
    class _FakeReader:
        def __init__(self):
            self.data = payload
            self.pos = 0

        def read(self, size):
            chunk = self.data[self.pos:self.pos + size]
            self.pos += size
            return chunk

        def read_int(self):
            return struct.unpack("<i", self.read(4))[0]

        def read_long(self):
            return struct.unpack("<q", self.read(8))[0]

        def read_double(self):
            return struct.unpack("<d", self.read(8))[0]

        def tgread_string(self):
            length = self.read(1)[0]
            if length == 254:
                length = struct.unpack("<I", self.read(3) + b"\x00")[0]
                data = self.read(length)
                self.read(-length % 4)
            else:
                data = self.read(length)
                self.read(-(length + 1) % 4)
            return data.decode("utf-8")

    return _FakeReader()


def _emit(text):
    """parse + emit helper returning (source, emitted, parse_skipped, emit_skipped)."""
    _layer, constructors, parse_skipped = parse_schema(text)
    source, emitted, emit_skipped = emit_module(constructors, 229, 227, "test")
    return source, emitted, parse_skipped, emit_skipped


def _emitted_module(text):
    namespace = {}
    source, _emitted, _parse_skipped, _emit_skipped = _emit(text)
    exec(compile(source, "<tl_patch>", "exec"), namespace)
    return namespace


def test_parse_layer_and_constructors():
    assert parse_layer(SCHEMA) == 229
    layer, constructors, parse_skipped = parse_schema(SCHEMA)
    assert layer == 229
    assert parse_skipped == []
    by_name = {ctor.name: ctor for ctor in constructors}
    assert set(by_name) == {"polyfill.simple", "polyfill.rich"}
    rich = by_name["polyfill.rich"]
    assert rich.constructor_id == 0x05E2C3D9
    assert rich.result == "Rich"
    assert [arg.type_text for arg in rich.args] == [
        "#", "long", "string", "Vector<string>", "double", "true",
    ]
    title = rich.args[2]
    assert (title.flag_var, title.flag_index) == ("flags", 0)


def test_parse_schema_excludes_functions_section():
    _, constructors, _ = parse_schema(SCHEMA)
    assert all(ctor.name != "polyfill.do" for ctor in constructors)


def test_unparsable_lines_are_skipped_with_reason():
    text = (
        "polyfill.good#11111111 id:long = Good;\n"
        "polyfill.broken#ffffffff nope = Bad;\n"
        "this is not tl at all\n"
    )
    _, constructors, parse_skipped = parse_schema(text)
    assert [ctor.name for ctor in constructors] == ["polyfill.good"]
    assert [name for name, _reason in parse_skipped] == ["polyfill.broken", "this is not tl at all"]


def test_emit_module_apply_updates_dict_in_place(monkeypatch):
    from telethon.tl import alltlobjects

    source, emitted, parse_skipped, emit_skipped = _emit(SCHEMA)
    assert emitted == [
        ("polyfill.simple", 0x1234ABC1),
        ("polyfill.rich", 0x05E2C3D9),
    ]
    assert parse_skipped == []
    assert emit_skipped == []

    namespace = _emitted_module(SCHEMA)
    assert namespace["polyfill_rich"].SUBCLASS_OF_ID == zlib.crc32(b"Rich")
    assert namespace["PATCH_INSTALLED_LAYER"] == 227

    original = dict(alltlobjects.tlobjects)
    monkeypatch.setattr(alltlobjects, "tlobjects", original)
    namespace["apply"]()
    assert alltlobjects.tlobjects is original
    assert 0x1234ABC1 in alltlobjects.tlobjects
    assert 0x05E2C3D9 in alltlobjects.tlobjects


def test_from_reader_parses_flags_vector_and_optionals():
    payload = (
        struct.pack("<i", 0b1011)
        + struct.pack("<q", 7)
        + _tg_string("hi")
        + struct.pack("<i", 0x15C4B51C)
        + struct.pack("<i", 2)
        + _tg_string("a")
        + _tg_string("bb")
        + struct.pack("<d", 1.5)
    )
    namespace = _emitted_module(SCHEMA)

    obj = namespace["polyfill_rich"].from_reader(_packed_reader(payload))
    assert obj.flags == 0b1011
    assert obj.id == 7
    assert obj.title == "hi"
    assert obj.tags == ["a", "bb"]
    assert obj.score == 1.5
    assert obj.alive is False
    assert obj.to_dict()["_"] == "polyfill.rich"


def test_from_reader_absent_flags_yield_none():
    payload = struct.pack("<i", 0) + struct.pack("<q", 9)
    namespace = _emitted_module(SCHEMA)

    obj = namespace["polyfill_rich"].from_reader(_packed_reader(payload))
    assert obj.title is None
    assert obj.tags is None
    assert obj.score is None
    assert obj.alive is False


def test_unsupported_args_are_skipped_not_fatal():
    text = (
        "polyfill.good#11111111 id:long = Good;\n"
        "polyfill.generic#22222222 x:!X = Bad;\n"
        "polyfill.nested#33333333 xs:Vector<Vector<int>> = Bad;\n"
        "polyfill.bare#44444444 p:peerUser = Bad;\n"
    )
    source, emitted, _parse_skipped, emit_skipped = _emit(text)
    assert emitted == [("polyfill.good", 0x11111111)]
    assert [name for name, _reason in emit_skipped] == [
        "polyfill.generic", "polyfill.nested", "polyfill.bare",
    ]
    assert "polyfill_good" in source
