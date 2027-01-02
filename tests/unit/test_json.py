from __future__ import annotations

import base64
import datetime
import decimal
import enum
import gc
import itertools
import json
import math
import string
import sys
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Literal, NamedTuple, TypedDict, Union

import pytest

import msgspec

from .utils import emscripten_stack_limited

UTC = datetime.timezone.utc


class FruitInt(enum.IntEnum):
    APPLE = -1
    BANANA = 2


class FruitStr(enum.Enum):
    APPLE = "apple"
    BANANA = "banana"


class Person(msgspec.Struct):
    first: str
    last: str
    age: int
    prefect: bool = False


class PersonArray(msgspec.Struct, array_like=True):
    first: str
    last: str
    age: int
    prefect: bool = False


class Node(msgspec.Struct):
    left: Node | None = None
    right: Node | None = None


class Custom:
    def __init__(self, x, y):
        self.x = x
        self.y = y

    def __eq__(self, other):
        return self.x == other.x and self.y == other.y


class TestInvalidJSONTypes:
    def test_invalid_type_union(self):
        literal = Literal["a", "b"]
        types = [
            FruitStr,
            literal,
            str,
            datetime.datetime,
            datetime.date,
            bytes,
            bytearray,
        ]
        for length in [2, 3, 4]:
            for types in itertools.combinations(types, length):
                if set(types) in ({bytes, bytearray}, {str, literal}):
                    continue
                with pytest.raises(TypeError, match="not supported"):
                    msgspec.json.Decoder(Union[types])

    def test_invalid_dict_key_type_errors_at_runtime(self):
        # We used to check this statically at TypeNode build time, but this was
        # a pain. We now just ensure invalid types error at runtime.
        with pytest.raises(
            msgspec.ValidationError, match="Expected `array`, got `str`"
        ):
            msgspec.json.decode(b'{"x": 1}', type=dict[tuple[int, int], int])


class TestEncodeFunction:
    def test_encode(self):
        assert msgspec.json.encode(1) == b"1"

    def test_encode_error(self):
        with pytest.raises(TypeError):
            msgspec.json.encode(object())

    @pytest.mark.parametrize(
        "obj", ["\ud800", "a\ud800b", ["a\ud800b"], {"a\ud800b": 1}]
    )
    def test_encode_lone_surrogate(self, obj):
        with pytest.raises(msgspec.EncodeError, match="lone surrogates"):
            msgspec.json.encode(obj)

    def test_encode_lone_surrogate_sorted_dict_key(self):
        with pytest.raises(msgspec.EncodeError, match="lone surrogates"):
            msgspec.json.encode({"a\ud800b": 1}, order="sorted")

    @pytest.mark.parametrize("order", [None, "deterministic", "sorted"])
    def test_encode_attrs_lone_surrogate_unset_key(self, order):
        attrs = pytest.importorskip("attrs")

        @attrs.define(slots=False)
        class Record:
            field: int

        obj = Record(3)
        obj.__dict__["x\ud800"] = msgspec.UNSET
        assert msgspec.json.decode(msgspec.json.encode(obj, order=order)) == {
            "field": 3
        }

        obj.__dict__["x\ud800"] = 1
        with pytest.raises(msgspec.EncodeError, match="lone surrogates"):
            msgspec.json.encode(obj, order=order)

    def test_encode_large_object(self):
        """Check that buffer resize works"""
        data = "x" * 4097
        assert msgspec.json.encode(data) == f'"{data}"'.encode()

    def test_encode_no_enc_hook(self):
        class Foo:
            pass

        with pytest.raises(
            TypeError, match="Encoding objects of type Foo is unsupported"
        ):
            msgspec.json.encode(Foo())

    def test_encode_enc_hook(self):
        unsupported = object()

        def enc_hook(x):
            assert x is unsupported
            return "hello"

        orig_refcount = sys.getrefcount(enc_hook)

        res = msgspec.json.encode(unsupported, enc_hook=enc_hook)
        assert msgspec.json.encode("hello") == res
        assert sys.getrefcount(enc_hook) == orig_refcount

    def test_encode_enc_hook_errors(self):
        def enc_hook(x):
            raise TypeError("bad")

        orig_refcount = sys.getrefcount(enc_hook)

        with pytest.raises(TypeError, match="bad"):
            msgspec.json.encode(object(), enc_hook=enc_hook)

        assert sys.getrefcount(enc_hook) == orig_refcount

    def test_encode_parse_arguments_errors(self):
        with pytest.raises(TypeError, match="Missing 1 required argument"):
            msgspec.json.encode()

        with pytest.raises(TypeError, match="Extra positional arguments"):
            msgspec.json.encode(1, lambda x: None)

        with pytest.raises(TypeError, match="Extra positional arguments"):
            msgspec.json.encode(1, 2, 3)

        with pytest.raises(TypeError, match="Extra keyword arguments"):
            msgspec.json.encode(1, bad=1)

        with pytest.raises(TypeError, match="Extra keyword arguments"):
            msgspec.json.encode(1, enc_hook=lambda x: None, extra="extra")


class TestEncoderMisc:
    def rec_obj1(self):
        o = []
        o.append(o)
        return o

    def rec_obj2(self):
        o = ([],)
        o[0].append(o)
        return o

    def rec_obj3(self):
        o = {}
        o["a"] = o
        return o

    def rec_obj4(self):
        class Box(msgspec.Struct):
            a: Box

        o = Box(None)
        o.a = o
        return o

    @pytest.mark.parametrize("case", [1, 2, 3, 4])
    @emscripten_stack_limited
    def test_encode_infinite_recursive_object_errors(self, case):
        enc = msgspec.json.Encoder()
        o = getattr(self, "rec_obj%d" % case)()
        with pytest.raises(RecursionError):
            enc.encode(o)

    def test_encode_no_enc_hook(self):
        class Foo:
            pass

        enc = msgspec.json.Encoder()
        assert enc.enc_hook is None

        with pytest.raises(
            TypeError, match="Encoding objects of type Foo is unsupported"
        ):
            enc.encode(Foo())

    def test_encode_enc_hook(self):
        unsupported = object()

        def enc_hook(x):
            assert x is unsupported
            return "hello"

        orig_refcount = sys.getrefcount(enc_hook)

        enc = msgspec.json.Encoder(enc_hook=enc_hook)

        assert enc.enc_hook is enc_hook
        assert sys.getrefcount(enc.enc_hook) == orig_refcount + 2
        assert sys.getrefcount(enc_hook) == orig_refcount + 1

        res = enc.encode(unsupported)
        assert enc.encode("hello") == res

        del enc
        assert sys.getrefcount(enc_hook) == orig_refcount

    def test_encode_enc_hook_errors(self):
        def enc_hook(x):
            raise TypeError("bad")

        enc = msgspec.json.Encoder(enc_hook=enc_hook)

        with pytest.raises(TypeError, match="bad"):
            enc.encode(object())

    def test_encode_enc_hook_recurses(self):
        class Node:
            def __init__(self, a):
                self.a = a

        def enc_hook(x):
            return {"type": "Node", "a": x.a}

        enc = msgspec.json.Encoder(enc_hook=enc_hook)

        msg = enc.encode(Node(Node(1)))
        res = json.loads(msg)
        assert res == {"type": "Node", "a": {"type": "Node", "a": 1}}

    @emscripten_stack_limited
    def test_encode_enc_hook_recursion_error(self):
        enc = msgspec.json.Encoder(enc_hook=lambda x: x)

        with pytest.raises(RecursionError):
            enc.encode(object())

    def test_encode_into_bad_arguments(self):
        enc = msgspec.json.Encoder()

        with pytest.raises(TypeError, match="bytearray"):
            enc.encode_into(1, b"test")

        with pytest.raises(TypeError):
            enc.encode_into(1, bytearray(), "bad")

        with pytest.raises(TypeError):
            enc.encode_into(1, bytearray(), None)

        with pytest.raises(ValueError, match="offset"):
            enc.encode_into(1, bytearray(), -2)

    @pytest.mark.parametrize("buf_size", [0, 1, 16, 55, 60])
    def test_encode_into(self, buf_size):
        enc = msgspec.json.Encoder()

        msg = {"key": "x" * 48}
        encoded = msgspec.json.encode(msg)

        buf = bytearray(buf_size)
        out = enc.encode_into(msg, buf)
        assert out is None
        assert buf == encoded

    def test_encode_into_offset(self):
        enc = msgspec.json.Encoder()
        msg = {"key": "value"}
        encoded = enc.encode(msg)

        # Offset 0 is default
        buf = bytearray()
        enc.encode_into(msg, buf, 0)
        assert buf == encoded

        # Offset in bounds uses the provided offset
        buf = bytearray(b"01234")
        enc.encode_into(msg, buf, 2)
        assert buf == b"01" + encoded

        # Offset out of bounds extends, filling the gap with zeros
        buf = bytearray(b"01234")
        enc.encode_into(msg, buf, 10)
        assert buf == b"01234" + bytes(5) + encoded

        # Offset in bounds doesn't shrink the buffer capacity
        buf = bytearray(1000)
        capacity = buf.__sizeof__()
        enc.encode_into(msg, buf, 4)
        assert buf == bytes(4) + encoded
        assert buf.__sizeof__() == capacity

        # Offset -1 means append at end
        buf = bytearray(b"01234")
        enc.encode_into(msg, buf, -1)
        assert buf == b"01234" + encoded

    def test_encode_into_handles_errors_properly(self):
        enc = msgspec.json.Encoder()
        out1 = enc.encode([1, 2, 3])

        msg = [1, 2, object()]
        buf = bytearray()
        with pytest.raises(TypeError):
            enc.encode_into(msg, buf)

        assert buf  # buffer isn't reset upon error

        # Encoder still works
        out2 = enc.encode([1, 2, 3])
        assert out1 == out2

    @pytest.mark.parametrize("msg", [object(), [1, 2, object()]])
    def test_encode_into_offset_error_hides_stale_bytes(self, msg):
        enc = msgspec.json.Encoder()
        prefix = enc.encode(0)
        buf = bytearray(b"Z" * 256)
        enc.encode_into(0, buf)
        assert buf == prefix

        # An error after extending the buffer doesn't expose its old contents
        with pytest.raises(TypeError):
            enc.encode_into(msg, buf, 20)
        assert buf.startswith(prefix + bytes(20 - len(prefix)))
        assert b"Z" not in buf

    @pytest.mark.parametrize(
        "offset",
        [sys.maxsize, (sys.maxsize // 3) * 2 + 10, (sys.maxsize // 3) * 2 + 1],
    )
    def test_encode_into_large_offset_overflow(self, offset):
        enc = msgspec.json.Encoder()
        buf = bytearray(b"abc")
        with pytest.raises(MemoryError):
            enc.encode_into(1, buf, offset)
        assert buf == b"abc"

    @pytest.mark.parametrize("n", range(3))
    @pytest.mark.parametrize("iterable", [False, True])
    def test_encode_lines(self, n, iterable):
        class custom:
            def __init__(self, x):
                self.x = x

            def __str__(self):
                return f"<{self.x}>"

        enc = msgspec.json.Encoder(enc_hook=str)

        items = [{"x": i, "y": custom(i)} for i in range(n)]
        sol = b"".join(enc.encode(i) + b"\n" for i in items)
        if iterable:
            items = (i for i in items)

        res = enc.encode_lines(items)
        assert res == sol

    @pytest.mark.parametrize("iterable", [False, True])
    def test_encode_lines_iterable_unsupported_item_errors(self, iterable):
        enc = msgspec.json.Encoder()

        def gen():
            yield 1
            yield object()

        items = gen() if iterable else list(gen())

        with pytest.raises(TypeError):
            enc.encode_lines(items)

    def test_encode_lines_iterable_iter_error(self):
        enc = msgspec.json.Encoder()

        class noiter:
            def __iter__(self):
                raise ValueError("Oh no!")

        with pytest.raises(ValueError, match="Oh no!"):
            enc.encode_lines(noiter())

    def test_encode_lines_iterable_next_error(self):
        enc = msgspec.json.Encoder()

        def gen():
            yield 1
            raise ValueError("Oh no!")

        with pytest.raises(ValueError, match="Oh no!"):
            enc.encode_lines(gen())


class TestDecodeFunction:
    def test_decode(self):
        assert msgspec.json.decode(b"[1, 2, 3]") == [1, 2, 3]

    def test_decode_from_str(self):
        assert msgspec.json.decode("[1, 2, 3]") == [1, 2, 3]

        with pytest.raises(msgspec.DecodeError, match="truncated"):
            assert msgspec.json.decode("[1, 2, 3")

    def test_decode_type_keyword(self):
        assert msgspec.json.decode(b"[1, 2, 3]", type=set[int]) == {1, 2, 3}

        with pytest.raises(msgspec.ValidationError):
            assert msgspec.json.decode(b"[1, 2, 3]", type=set[str])

    def test_decode_type_any(self):
        assert msgspec.json.decode(b"[1, 2, 3]", type=Any) == [1, 2, 3]

    @pytest.mark.parametrize("array_like", [False, True])
    def test_decode_type_struct(self, array_like):
        class Point(msgspec.Struct, array_like=array_like):
            x: int
            y: int

        msg = msgspec.json.encode(Point(1, 2))

        for _ in range(2):
            assert msgspec.json.decode(msg, type=Point) == Point(1, 2)

    def test_decode_type_struct_invalid_type(self):
        class Test(msgspec.Struct):
            x: 1

        with pytest.raises(TypeError):
            msgspec.json.decode(b"{}", type=Test)

    def test_decode_invalid_type(self):
        with pytest.raises(TypeError, match="Type '1' is not supported"):
            msgspec.json.decode(b"[]", type=1)

    def test_decode_invalid_buf(self):
        with pytest.raises(TypeError):
            msgspec.json.decode(1)

    def test_decode_parse_arguments_errors(self):
        buf = b"[1, 2, 3]"

        with pytest.raises(TypeError, match="Missing 1 required argument"):
            msgspec.json.decode()

        with pytest.raises(TypeError, match="Extra positional arguments"):
            msgspec.json.decode(buf, list[int])

        with pytest.raises(TypeError, match="Extra positional arguments"):
            msgspec.json.decode(buf, 2, 3)

        with pytest.raises(TypeError, match="Extra keyword arguments"):
            msgspec.json.decode(buf, bad=1)

        with pytest.raises(TypeError, match="Extra keyword arguments"):
            msgspec.json.decode(buf, type=list[int], extra=1)

    def test_decode_with_trailing_characters_errors(self):
        with pytest.raises(msgspec.DecodeError):
            msgspec.json.decode(b'[1, 2, 3]"trailing"')


class TestDecoderMisc:
    def test_decode_from_str(self):
        dec = msgspec.json.Decoder()
        assert dec.decode("[1, 2, 3]") == [1, 2, 3]

        with pytest.raises(msgspec.DecodeError, match="truncated"):
            assert dec.decode("[1, 2, 3")

    def test_decoder_type_attribute(self):
        dec = msgspec.json.Decoder()
        assert dec.type is Any

        dec = msgspec.json.Decoder(int)
        assert dec.type is int

    def test_decoder_repr(self):
        typ = list[dict[str, float]]
        dec = msgspec.json.Decoder(typ)
        assert repr(dec) == f"msgspec.json.Decoder({typ!r})"

        dec = msgspec.json.Decoder()
        assert repr(dec) == f"msgspec.json.Decoder({Any!r})"

    def test_decode_with_trailing_characters_errors(self):
        dec = msgspec.json.Decoder()

        with pytest.raises(msgspec.DecodeError):
            dec.decode(b'[1, 2, 3]"trailing"')

    @pytest.mark.parametrize(
        "msg",
        ["", "\n", "1", "  1", "1\t\r\n", "1\n\r\t 2", "1\n2\n", "1\n2\n3\n"],
    )
    def test_decode_lines(self, msg):
        dec = msgspec.json.Decoder()
        sol = []
        for part in msg.splitlines():
            if part := part.strip():
                sol.append(dec.decode(part))

        res = dec.decode_lines(msg)
        assert res == sol

    def test_decode_lines_typed(self):
        class Ex(msgspec.Struct):
            x: int

        sol = [Ex(1), Ex(2)]
        buf = msgspec.json.Encoder().encode_lines(sol)
        res = msgspec.json.Decoder(Ex).decode_lines(buf)
        assert res == sol

    def test_decode_lines_typed_error(self):
        class Ex(msgspec.Struct):
            x: int

        buf = b'{"x": 1}\n{"x": "bad"}\n'

        dec = msgspec.json.Decoder(Ex)
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode_lines(buf)

        assert "Expected `int`, got `str`" in str(rec.value)
        assert "`$[1].x" in str(rec.value)

    def test_decode_lines_malformed(self):
        buf = b'{"x": 1}\n{"x": efg'
        dec = msgspec.json.Decoder()
        with pytest.raises(msgspec.DecodeError, match="malformed"):
            dec.decode_lines(buf)

    def test_decode_lines_bad_call(self):
        dec = msgspec.json.Decoder()

        with pytest.raises(TypeError):
            dec.decode()

        with pytest.raises(TypeError):
            dec.decode("{}", 2)

        with pytest.raises(TypeError):
            dec.decode(1)

    @pytest.mark.parametrize("buf", [b'"\\n\xff"', b'{"\\u0061\xff": 1}'])
    def test_decode_invalid_utf8_after_escape(self, buf):
        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            msgspec.json.decode(buf)

    @pytest.mark.parametrize(
        "buf",
        [
            b'{"y": "\xff", "x": 1}',
            b'{"x": 1, "y": "\xff"}',
            b'{"y": "' + b"a" * 64 + b"\xff" + b"a" * 64 + b'", "x": 1}',
            b'{"k\xff": 1, "x": 1}',
            b'{"y": {"k": "\xff"}, "x": 1}',
            b'{"y": ["\xff"], "x": 1}',
            b'{"y": "\xc0\x80", "x": 1}',  # overlong encoding of NUL
            b'{"y": "\xe0\x80\x80", "x": 1}',  # overlong 3-byte encoding
            b'{"y": "\xf0\x80\x80\x80", "x": 1}',  # overlong 4-byte encoding
            b'{"y": "\xc3a", "x": 1}',  # invalid continuation byte
            b'{"y": "\xed\xa0\x80", "x": 1}',  # surrogate code point
            b'{"y": "\xf4\x90\x80\x80", "x": 1}',  # above U+10FFFF
            b'{"y": "\xc3", "x": 1}',  # truncated multi-byte sequence
            b'{"y": "aaaaaaa\xc3aaaaaaaa\xa9", "x": 1}',
            b'{"y": "\xc3\\n\xa9", "x": 1}',
            # Invalid byte after an escape (exercises the copy path that
            # decodes escapes into the scratch buffer).
            b'{"k\\n\xff": 1, "x": 1}',
        ],
    )
    def test_decode_invalid_utf8_in_skipped_field(self, buf):
        # Skipped (unknown) fields must be validated like converted ones:
        # JSON input must be valid UTF-8 throughout (RFC 8259 §8.1).
        class S(msgspec.Struct):
            x: int

        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            msgspec.json.decode(buf, type=S)

    @pytest.mark.parametrize("offset", range(8))
    def test_decode_valid_utf8_in_skipped_field(self, offset):
        class S(msgspec.Struct):
            x: int

        buf = b'{"y": "' + b"a" * offset + "é漢😀\\né漢😀".encode() + b'", "x": 1}'
        assert msgspec.json.decode(buf, type=S).x == 1

    @pytest.mark.parametrize("kind", ["typeddict", "dataclass"])
    def test_decode_invalid_utf8_in_skipped_key(self, kind):
        if kind == "typeddict":

            class Obj(TypedDict):
                x: int
        else:

            @dataclass
            class Obj:
                x: int

        for buf in (b'{"k\xff": 1, "x": 1}', b'{"k\\n\xff": 1, "x": 1}'):
            with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
                msgspec.json.decode(buf, type=Obj)

    @pytest.mark.parametrize(
        "buf",
        [b'{"k\xff": 1, "type": "A", "x": 1}', b'{"k\xff": 1, "x": 1}'],
    )
    def test_decode_invalid_utf8_in_skipped_union_key(self, buf):
        class A(msgspec.Struct, tag=True):
            x: int

        class B(msgspec.Struct, tag=True):
            x: int

        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            msgspec.json.decode(buf, type=Union[A, B])

    def test_decode_invalid_utf8_in_forbidden_unknown_key(self):
        class S(msgspec.Struct, forbid_unknown_fields=True):
            x: int

        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            msgspec.json.decode(b'{"k\xff": 1, "x": 1}', type=S)

    @pytest.mark.parametrize(
        "target, expected",
        [
            (uuid.UUID, r"Invalid UUID - at `\$\.x`"),
            (datetime.datetime, r"Invalid RFC3339 encoded datetime - at `\$\.x`"),
            (bytes, r"Invalid base64 encoded string - at `\$\.x`"),
            (int, r"Expected `int`, got `str` - at `\$\.x`"),
        ],
    )
    def test_decode_invalid_utf8_non_str_preserves_validation_error(
        self, target, expected
    ):
        S = msgspec.defstruct("S", [("x", target)])

        with pytest.raises(msgspec.ValidationError, match=expected):
            msgspec.json.decode(b'{"x": "\xff"}', type=S)

    def test_decode_invalid_utf8_non_str_dict_key_preserves_validation_error(self):
        with pytest.raises(
            msgspec.ValidationError, match=r"Expected `int`, got `str` - at `key`"
        ):
            msgspec.json.decode(b'{"\xff": 1}', type=dict[int, int])

    def test_decode_valid_escaped_utf8_in_skipped_field(self):
        class S(msgspec.Struct):
            x: int

        # An escaped key containing valid non-ASCII UTF-8 (copy path).
        buf = b'{"k\\ncaf\xc3\xa9": 1, "x": 1}'
        assert msgspec.json.decode(buf, type=S).x == 1

    def test_decode_lone_surrogate_str_input(self):
        # A str input containing lone surrogates cannot be encoded to UTF-8
        # for parsing; this must surface as DecodeError, not a bare
        # UnicodeEncodeError.
        with pytest.raises(msgspec.DecodeError, match="lone surrogates"):
            msgspec.json.decode('"\ud800"')
        with pytest.raises(msgspec.DecodeError, match="lone surrogates"):
            msgspec.json.Decoder().decode('"\ud800"')

    def test_decode_lone_surrogate_str_input_lines_and_format(self):
        with pytest.raises(msgspec.DecodeError, match="lone surrogates"):
            msgspec.json.Decoder().decode_lines('"\ud800"\n')
        with pytest.raises(msgspec.DecodeError, match="lone surrogates"):
            msgspec.json.format('"\ud800"')

    @pytest.mark.skipif(sys.version_info < (3, 12), reason="requires Python __buffer__")
    @pytest.mark.parametrize(
        "decode",
        [
            msgspec.json.decode,
            msgspec.json.Decoder().decode,
            msgspec.json.Decoder().decode_lines,
            msgspec.json.format,
        ],
    )
    def test_decode_buffer_unicode_encode_error_preserved(self, decode):
        error = UnicodeEncodeError("ascii", "é", 0, 1, "buffer exporter error")

        class Buffer:
            def __buffer__(self, flags):
                raise error

        with pytest.raises(UnicodeEncodeError) as exc:
            decode(Buffer())
        assert exc.value is error

    def test_decode_lines_invalid_utf8(self):
        decoder = msgspec.json.Decoder()
        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            decoder.decode_lines(b'{"ok": 1}\n{"bad": "\xff"}\n')
        assert decoder.decode_lines(b'{"ok": 2}\n') == [{"ok": 2}]

    def test_float_hook_unicode_error_preserved(self):
        error = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "callback error")

        def float_hook(value):
            raise error

        decoder = msgspec.json.Decoder(float_hook=float_hook)
        with pytest.raises(msgspec.ValidationError) as rec:
            decoder.decode(b"1.5")
        assert rec.value.__cause__ is error

    def test_decoder_init_float_hook(self):
        dec = msgspec.json.Decoder()
        assert dec.float_hook is None

        dec = msgspec.json.Decoder(float_hook=None)
        assert dec.float_hook is None

        dec = msgspec.json.Decoder(float_hook=decimal.Decimal)
        assert dec.float_hook is decimal.Decimal

        with pytest.raises(TypeError):
            dec = msgspec.json.Decoder(float_hook=1)


class TestBoolAndNone:
    def test_encode_none(self):
        assert msgspec.json.encode(None) == b"null"

    def test_decode_none(self):
        assert msgspec.json.decode(b"null") is None
        assert msgspec.json.decode(b"   null   ") is None

    @pytest.mark.parametrize("s", [b"nul", b"nulll", b"nuul", b"nulp"])
    def test_decode_none_malformed(self, s):
        with pytest.raises(msgspec.DecodeError):
            msgspec.json.decode(s)

    def test_decode_none_typed(self):
        with pytest.raises(
            msgspec.ValidationError, match="Expected `int | null`, got `str`"
        ):
            msgspec.json.decode(b'"test"', type=int | None)

    def test_encode_true(self):
        assert msgspec.json.encode(True) == b"true"

    def test_decode_true(self):
        assert msgspec.json.decode(b"true") is True
        assert msgspec.json.decode(b"   true   ") is True

    @pytest.mark.parametrize("s", [b"tru", b"truee", b"trru", b"trup"])
    def test_decode_true_malformed(self, s):
        with pytest.raises(msgspec.DecodeError):
            msgspec.json.decode(s)

    def test_encode_false(self):
        assert msgspec.json.encode(False) == b"false"

    def test_decode_false(self):
        assert msgspec.json.decode(b"false") is False
        assert msgspec.json.decode(b"   false   ") is False

    @pytest.mark.parametrize("s", [b"fals", b"falsee", b"faase", b"falsp"])
    def test_decode_false_malformed(self, s):
        with pytest.raises(msgspec.DecodeError):
            msgspec.json.decode(s)

    def test_decode_bool_typed(self):
        with pytest.raises(msgspec.ValidationError, match="Expected `bool`, got `str`"):
            msgspec.json.decode(b'"test"', type=bool)


class TestStrings:
    STRINGS = [
        ("", b'""'),
        ("a", b'"a"'),
        (" a b c d", b'" a b c d"'),
        ("123 á 456", b'"123 \xc3\xa1 456"'),
        ("á 456", b'"\xc3\xa1 456"'),
        ("123 á", b'"123 \xc3\xa1"'),
        ("123 𝄞 456", b'"123 \xf0\x9d\x84\x9e 456"'),
        ("𝄞 456", b'"\xf0\x9d\x84\x9e 456"'),
        ("123 𝄞", b'"123 \xf0\x9d\x84\x9e"'),
        ('123 \b\n\f\r\t"\\ 456', b'"123 \\b\\n\\f\\r\\t\\"\\\\ 456"'),
        ('\b\n\f\r\t"\\ 456', b'"\\b\\n\\f\\r\\t\\"\\\\ 456"'),
        ('123 \b\n\f\r\t"\\', b'"123 \\b\\n\\f\\r\\t\\"\\\\"'),
        ("123 \x01\x02\x03 456", b'"123 \\u0001\\u0002\\u0003 456"'),
        ("\x01\x02\x03 456", b'"\\u0001\\u0002\\u0003 456"'),
        ("123 \x01\x02\x03", b'"123 \\u0001\\u0002\\u0003"'),
    ]

    @pytest.mark.parametrize("decoded, encoded", STRINGS)
    def test_encode_str(self, decoded, encoded):
        assert msgspec.json.encode(decoded) == encoded

    @pytest.mark.parametrize("length", [*range(1, 17), 25, 33, 63, 255])
    @pytest.mark.parametrize("esc1", ["\n", "\x01"])
    @pytest.mark.parametrize("esc2", ["\n", "\x01"])
    @pytest.mark.parametrize("adjacent", [False, True])
    def test_encode_str_unroll_escapes(self, length, esc1, esc2, adjacent):
        """Exercise all the branches in the unrolled loops in the JSON str
        encoding functions"""
        base = list(itertools.islice(itertools.cycle(string.ascii_letters), length))
        if adjacent:

            def gen():
                for i in range(length - 1):
                    s = base.copy()
                    s[i] = esc1
                    s[i + 1] = esc2
                    yield "".join(s)

        else:

            def gen():
                for i in range(length):
                    s = base.copy()
                    s[i] = esc1
                    if i + 2 < length:
                        s[i + 2] = esc2
                    else:
                        s[0] = esc2
                    yield "".join(s)

        for s in gen():
            sol = json.dumps(s, ensure_ascii=False).encode("utf-8")
            res = msgspec.json.encode(s)
            assert res == sol

    @pytest.mark.parametrize("decoded, encoded", STRINGS)
    def test_decode_str(self, decoded, encoded):
        assert msgspec.json.decode(encoded) == decoded

    @pytest.mark.parametrize(
        "decoded, encoded",
        [
            ("123 Á 456", b'"123 \\u00C1 456"'),
            ("Á 456", b'"\\u00C1 456"'),
            ("123 Á", b'"123 \\u00C1"'),
            ("123 𝄞 456", b'"123 \\ud834\\udd1e 456"'),
            ("𝄞 456", b'"\\ud834\\udd1e 456"'),
            ("123 𝄞", b'"123 \\ud834\\udd1e"'),
            ("123 𝄞 456", b'"123 \\uD834\\uDD1E 456"'),
        ],
    )
    def test_decode_str_unicode_escapes(self, decoded, encoded):
        assert msgspec.json.decode(encoded) == decoded

    @pytest.mark.parametrize(
        "s, error",
        [
            (b'"\\u00cz 123"', "invalid character in unicode escape"),
            (b'"\\ud834\\uddz0 123"', "invalid character in unicode escape"),
            (b'"\\ud834"', "truncated"),
            (b'"\\ud834 1234567"', "unexpected end of escaped utf-16 surrogate pair"),
            (b'"\\udc00"', "invalid utf-16 surrogate pair"),
            (b'"\\udfff"', "invalid utf-16 surrogate pair"),
            (b'"\\ud834\\udb99"', "invalid utf-16 surrogate pair"),
            (b'"\\ud834\\ue000"', "invalid utf-16 surrogate pair"),
            (b'"\\v"', "invalid escape character in string"),
        ],
    )
    def test_decode_str_malformed_escapes(self, s, error):
        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s)

    def test_decode_str_invalid_byte(self):
        with pytest.raises(msgspec.DecodeError, match="invalid character"):
            msgspec.json.decode(b'"123 \x00 456"')

        with pytest.raises(msgspec.DecodeError, match="invalid character"):
            msgspec.json.decode(b'"123 \x01 456"')

    def test_decode_str_missing_closing_quote(self):
        with pytest.raises(msgspec.DecodeError, match="truncated"):
            msgspec.json.decode(b'"test')

    @pytest.mark.parametrize("length", range(10))
    @pytest.mark.parametrize("in_list", [False, True])
    @pytest.mark.parametrize("unicode", [False, True])
    @pytest.mark.parametrize("escape", [False, True])
    def test_decode_str_lengths(self, length, in_list, unicode, escape):
        """A test designed to get full coverage of the unrolled loops in the
        string parsing routine"""
        if unicode:
            prefix = "𝄞\nÁ\t\n𝄞Á" if escape else "𝄞Á"
        else:
            prefix = "a\nb\t\ncd" if escape else ""
        s = prefix + string.ascii_letters[:length]
        sol = [s, 1] if in_list else s
        buf = msgspec.json.encode(sol)
        res = msgspec.json.decode(buf)
        assert res == sol

        left, _, right = buf.rpartition(b'"')
        buf2 = left + b'\x01"' + right
        with pytest.raises(msgspec.DecodeError, match="invalid character"):
            msgspec.json.decode(buf2)

        # Test str skipping
        class Test(msgspec.Struct):
            x: int

        buf3 = msgspec.json.encode({"y": sol, "x": 1})
        msgspec.json.decode(buf3, type=Test)


class TestBinary:
    @pytest.mark.parametrize(
        "x", [b"", b"a", b"ab", b"abc", b"abcd", b"abcde", b"abcdef", b"\x00\xff"]
    )
    @pytest.mark.parametrize("type", [bytes, bytearray, memoryview])
    def test_encode_binary(self, x, type):
        x = type(x)
        s = msgspec.json.encode(x)
        expected = b'"' + base64.b64encode(x) + b'"'
        assert s == expected

    @pytest.mark.parametrize(
        "x", [b"", b"a", b"ab", b"abc", b"abcd", b"abcde", b"abcdef", b"\x00\xff"]
    )
    @pytest.mark.parametrize("type", [bytes, bytearray, memoryview])
    def test_decode_binary(self, x, type):
        s = b'"' + base64.b64encode(x) + b'"'
        res = msgspec.json.decode(s, type=type)
        assert res == bytes(x)
        assert isinstance(res, type)

    @pytest.mark.parametrize("n", [1023, 1024, 1025])
    def test_roundtrip_random(self, n, rand):
        for _ in range(10):
            x = rand.bytes(n)
            s = msgspec.json.encode(x)
            x2 = msgspec.json.decode(s, type=bytes)
            assert x == x2

    @pytest.mark.parametrize(
        "s", [b'"Y"', b'"YQ"', b'"YQ="', b'"YQI"', b'"YQI=="', b'"YQJj="', b'"AB*D"']
    )
    def test_malformed_base64_encoding(self, s):
        with pytest.raises(
            msgspec.ValidationError, match="Invalid base64 encoded string"
        ):
            msgspec.json.decode(s, type=bytes)


class TestDatetime:
    def test_encode_datetime(self):
        # All fields, zero padded
        x = datetime.datetime(1, 2, 3, 4, 5, 6, 7, UTC)
        s = msgspec.json.encode(x)
        assert s == b'"0001-02-03T04:05:06.000007Z"'

        # All fields, no zeros
        x = datetime.datetime(1234, 12, 31, 14, 56, 27, 123456, UTC)
        s = msgspec.json.encode(x)
        assert s == b'"1234-12-31T14:56:27.123456Z"'

    def test_encode_datetime_no_microsecond(self):
        x = datetime.datetime(1234, 12, 31, 14, 56, 27, 0, UTC)
        s = msgspec.json.encode(x)
        assert s == b'"1234-12-31T14:56:27Z"'

    @pytest.mark.parametrize(
        "dt, sol",
        [
            (datetime.datetime(1, 2, 3, 4, 5, 6), b'"0001-02-03T04:05:06"'),
            (datetime.datetime(1234, 12, 31, 14, 56, 27, 0), b'"1234-12-31T14:56:27"'),
            (
                datetime.datetime(1234, 12, 31, 14, 56, 27, 7),
                b'"1234-12-31T14:56:27.000007"',
            ),
            (
                datetime.datetime(1234, 12, 31, 14, 56, 27, 123456),
                b'"1234-12-31T14:56:27.123456"',
            ),
        ],
    )
    def test_encode_datetime_naive(self, dt, sol):
        res = msgspec.json.encode(dt)
        assert res == sol

    @pytest.mark.parametrize(
        "offset",
        [
            datetime.timedelta(0),
            datetime.timedelta(days=0, seconds=30),
            datetime.timedelta(days=0, seconds=-30),
        ],
    )
    def test_encode_datetime_offset_is_appx_equal_to_utc(self, offset):
        tz = datetime.timezone(offset)
        x = datetime.datetime(1234, 12, 31, 14, 56, 27, 123456, tz)
        s = msgspec.json.encode(x)
        assert s == b'"1234-12-31T14:56:27.123456Z"'

    @pytest.mark.parametrize(
        "offset, expected",
        [
            (
                datetime.timedelta(days=1, seconds=-30),
                b'"1234-12-31T14:56:27.123456+23:59"',
            ),
            (
                datetime.timedelta(days=-1, seconds=30),
                b'"1234-12-31T14:56:27.123456-23:59"',
            ),
            (
                datetime.timedelta(minutes=19, seconds=32, microseconds=130000),
                b'"1234-12-31T14:56:27.123456+00:20"',
            ),
            (
                datetime.timedelta(days=1, seconds=-29),
                b'"1234-12-31T14:56:27.123456+23:59"',
            ),
            (
                datetime.timedelta(days=-1, seconds=29),
                b'"1234-12-31T14:56:27.123456-23:59"',
            ),
            (
                datetime.timedelta(days=1, microseconds=-1),
                b'"1234-12-31T14:56:27.123456+23:59"',
            ),
            (
                datetime.timedelta(days=-1, microseconds=1),
                b'"1234-12-31T14:56:27.123456-23:59"',
            ),
        ],
    )
    def test_encode_datetime_offset_rounds_to_nearest_minute(self, offset, expected):
        tz = datetime.timezone(offset)
        x = datetime.datetime(1234, 12, 31, 14, 56, 27, 123456, tz)
        s = msgspec.json.encode(x)
        assert s == expected

    @pytest.mark.parametrize(
        "offset",
        [
            datetime.timedelta(days=1, seconds=-15),
            datetime.timedelta(days=-1, seconds=15),
            datetime.timedelta(days=1, microseconds=-1),
            datetime.timedelta(days=-1, microseconds=1),
        ],
    )
    def test_encode_datetime_offset_near_24_hours(self, offset):
        x = datetime.datetime(2020, 1, 1, 12, tzinfo=datetime.timezone(offset))
        res = msgspec.json.decode(msgspec.json.encode(x), type=datetime.datetime)
        # The closest valid offset is +/-23:59, so the error stays under a minute
        assert abs(res - x) < datetime.timedelta(minutes=1)

    def test_encode_datetime_zoneinfo(self):
        import zoneinfo

        try:
            x = datetime.datetime(
                2023, 1, 2, 3, 4, 5, 678, zoneinfo.ZoneInfo("America/Chicago")
            )
        except zoneinfo.ZoneInfoNotFoundError:
            # Some envs in CI do not have `tzdata`:
            pytest.skip(reason="Failed to load timezone")
        sol = msgspec.json.encode(x.isoformat())
        res = msgspec.json.encode(x)
        assert res == sol

    @pytest.mark.parametrize(
        "dt",
        [
            "0001-02-03T04:05:06.000007",
            "0001-02-03T04:05:06.007",
            "0001-02-03T04:05:06",
            "2021-12-11T21:19:22.123456",
        ],
    )
    @pytest.mark.parametrize("suffix", ["Z", "+00:00", "-00:00"])
    def test_decode_datetime_utc(self, dt, suffix):
        dt += suffix
        exp = datetime.datetime.fromisoformat(dt.replace("Z", "+00:00"))
        s = f'"{dt}"'.encode()
        res = msgspec.json.decode(s, type=datetime.datetime)
        assert res == exp

    @pytest.mark.parametrize(
        "dt",
        [
            "2000-12-31T12:00:01",
            "2000-01-01T00:00:01",
            "2000-01-31T12:01:01",
            "2000-02-01T12:01:01",
            "2000-02-28T12:01:01",
            "2000-02-29T12:01:01",
            "2000-03-01T12:01:01",
        ],
    )
    @pytest.mark.parametrize("sign", ["-", "+"])
    @pytest.mark.parametrize("hour", [0, 8, 12, 16, 23])
    @pytest.mark.parametrize("minute", [0, 30])
    def test_decode_datetime_with_timezone(self, dt, sign, hour, minute):
        s = f"{dt}{sign}{hour:02}:{minute:02}"
        json_s = f'"{s}"'.encode()
        exp = datetime.datetime.fromisoformat(s)
        res = msgspec.json.decode(json_s, type=datetime.datetime)
        assert res == exp

    @pytest.mark.skipif(
        hasattr(sys.flags, "gil") and not sys.flags.gil,
        reason="cache is disabled without GIL",
    )
    def test_decode_timezone_cache(self):
        msg = b'"2000-01-01T00:00:01+03:02"'
        tz = msgspec.json.decode(msg, type=datetime.datetime).tzinfo
        tz2 = msgspec.json.decode(msg, type=datetime.datetime).tzinfo
        assert tz is tz2
        del tz2
        assert sys.getrefcount(tz) <= 3  # 1 tz, 1 cache, 1 func call
        for _ in range(10):
            gc.collect()  # cache is cleared every 10 full collections

        # Since tz still has refcnt > 1, shouldn't be cleared
        tz2 = msgspec.json.decode(msg, type=datetime.datetime).tzinfo
        assert tz is tz2

    @pytest.mark.parametrize(
        "s",
        [
            "1234-01-02T03:04:05",
            "1234-01-02T03:04:05.123",
            "1234-01-02T03:04:05.123456",
        ],
    )
    def test_decode_datetime_naive(self, s):
        sol = datetime.datetime.fromisoformat(s)
        msg = f'"{s}"'.encode()
        res = msgspec.json.decode(msg, type=datetime.datetime)
        assert sol == res

    @pytest.mark.parametrize("t", ["T", "t"])
    @pytest.mark.parametrize("z", ["Z", "z"])
    def test_decode_datetime_not_case_sensitive(self, t, z):
        """Both T & Z can be upper/lowercase"""
        s = f'"0001-02-03{t}04:05:06.000007{z}"'.encode()
        exp = datetime.datetime(1, 2, 3, 4, 5, 6, 7, UTC)
        res = msgspec.json.decode(s, type=datetime.datetime)
        assert res == exp

    def test_decode_min_datetime(self):
        res = msgspec.json.decode(b'"0001-01-01T00:00:00Z"', type=datetime.datetime)
        exp = datetime.datetime.min.replace(tzinfo=UTC)
        assert res == exp

    def test_decode_max_datetime(self):
        res = msgspec.json.decode(
            b'"9999-12-31T23:59:59.999999Z"', type=datetime.datetime
        )
        exp = datetime.datetime.max.replace(tzinfo=UTC)
        assert res == exp

    @pytest.mark.parametrize(
        "msg, sol",
        [
            (
                b'"2022-01-02T03:04:05.1234564Z"',
                datetime.datetime(2022, 1, 2, 3, 4, 5, 123456, UTC),
            ),
            (
                b'"2022-01-02T03:04:05.1234565Z"',
                datetime.datetime(2022, 1, 2, 3, 4, 5, 123457, UTC),
            ),
            (
                b'"2022-01-02T03:04:05.12345650000000000001Z"',
                datetime.datetime(2022, 1, 2, 3, 4, 5, 123457, UTC),
            ),
            (
                b'"2022-01-02T03:04:05.9999995Z"',
                datetime.datetime(2022, 1, 2, 3, 4, 6, 0, UTC),
            ),
            (
                b'"2022-01-02T03:04:59.9999995Z"',
                datetime.datetime(2022, 1, 2, 3, 5, 0, 0, UTC),
            ),
            (
                b'"2022-01-02T03:59:59.9999995Z"',
                datetime.datetime(2022, 1, 2, 4, 0, 0, 0, UTC),
            ),
            (
                b'"2022-01-02T23:59:59.9999995Z"',
                datetime.datetime(2022, 1, 3, 0, 0, 0, 0, UTC),
            ),
            (
                b'"2022-02-28T23:59:59.9999995Z"',
                datetime.datetime(2022, 3, 1, 0, 0, 0, 0, UTC),
            ),
        ],
    )
    def test_decode_datetime_nanos(self, msg, sol):
        res = msgspec.json.decode(msg, type=datetime.datetime)
        assert res == sol

    @pytest.mark.parametrize(
        "lax, strict",
        [
            ("2022-01-02T03:04:05+0102", "2022-01-02T03:04:05+01:02"),
            ("2022-01-02T03:04:05-0102", "2022-01-02T03:04:05-01:02"),
            ("2022-01-02 03:04:05", "2022-01-02T03:04:05"),
        ],
    )
    def test_decode_datetime_rfc3339_relaxed(self, lax, strict):
        """msgspec supports a few relaxations of the RFC3339 format."""
        sol = datetime.datetime.fromisoformat(strict)
        msg = msgspec.json.encode(lax)
        res = msgspec.json.decode(msg, type=datetime.datetime)
        assert res == sol

    @pytest.mark.parametrize(
        "s",
        [
            # Incorrect field lengths
            b'"001-02-03T04:05:06.000007Z"',
            b'"0001-2-03T04:05:06.000007Z"',
            b'"0001-02-3T04:05:06.000007Z"',
            b'"0001-02-03T4:05:06.000007Z"',
            b'"0001-02-03T04:5:06.000007Z"',
            b'"0001-02-03T04:05:6.000007Z"',
            b'"0001-02-03T04:05:06.000007+0:00"',
            b'"0001-02-03T04:05:06.000007+00:0"',
            b'"0001-02-03T04:05:06.000007+000"',
            # Trailing data
            b'"0001-02-03T04:05:06.000007+00:000"',
            b'"0001-02-03T04:05:06.000007+00000"',
            b'"0001-02-03T04:05:06.000007Z0"',
            b'"0001-02-03T04:05:06a"',
            b'"0001-02-03T04:05:06.000007a"',
            # NUL byte
            b'"0001-02-03T04:05:06\\u0000"',
            b'"0001-02-03T04:05:06\\u0000Z"',
            b'"0001-02-03T04:05:06.000007\\u0000+05:00"',
            # Truncated
            b'"0001-02-03T04:05:"',
            # Missing +/-
            b'"0001-02-03T04:05:06.00000700:00"',
            # Missing digits after decimal
            b'"0001-02-03T04:05:06."',
            b'"0001-02-03T04:05:06.Z"',
            # Invalid characters
            b'"000a-02-03T04:05:06.000007Z"',
            b'"0001-0a-03T04:05:06.000007Z"',
            b'"0001-02-0aT04:05:06.000007Z"',
            b'"0001-02-03T0a:05:06.000007Z"',
            b'"0001-02-03T04:0a:06.000007Z"',
            b'"0001-02-03T04:05:0a.000007Z"',
            b'"0001-02-03T04:05:06.00000aZ"',
            b'"0001-02-03T04:05:06.000007a"',
            b'"0001-02-03T04:05:06.000007+0a:00"',
            b'"0001-02-03T04:05:06.000007+00:0a"',
            b'"0001-02-03T04:05:06.000007+0a00"',
            b'"0001-02-03T04:05:06.000007+000a"',
            # Year out of range
            b'"0000-02-03T04:05:06.000007Z"',
            # Month out of range
            b'"0001-00-03T04:05:06.000007Z"',
            b'"0001-13-03T04:05:06.000007Z"',
            # Day out of range for month
            b'"0001-02-00T01:05:06.000007Z"',
            b'"0001-02-29T01:05:06.000007Z"',
            b'"2000-02-30T01:05:06.000007Z"',
            # Hour out of range
            b'"0001-02-03T24:05:06.000007Z"',
            # Minute out of range
            b'"0001-02-03T04:60:06.000007Z"',
            # Second out of range
            b'"0001-02-03T04:05:60.000007Z"',
            # Timezone hour out of range
            b'"0001-02-03T04:05:06.000007+24:00"',
            b'"0001-02-03T04:05:06.000007-24:00"',
            # Timezone minute out of range
            b'"0001-02-03T04:05:06.000007+00:60"',
            b'"0001-02-03T04:05:06.000007-00:60"',
        ],
    )
    def test_decode_datetime_malformed(self, s):
        with pytest.raises(msgspec.ValidationError, match="Invalid RFC3339"):
            msgspec.json.decode(s, type=datetime.datetime)


class TestIntegers:
    @pytest.mark.parametrize("ndigits", range(21))
    def test_encode_int(self, ndigits):
        if ndigits == 0:
            s = b"0"
        else:
            s = "".join(
                itertools.islice(itertools.cycle("123456789"), ndigits)
            ).encode()

        x = int(s)
        assert msgspec.json.encode(x) == s
        if 0 < ndigits < 20:
            assert msgspec.json.encode(-x) == b"-" + s

    @pytest.mark.parametrize("x", [-(2**63 + 1), -(2**63), 2**64 - 1, 2**64])
    def test_encode_big_integers(self, x):
        assert msgspec.json.encode(x) == str(x).encode()

    @pytest.mark.parametrize("ndigits", range(21))
    def test_decode_int(self, ndigits):
        if ndigits == 0:
            s = b"0"
        else:
            s = "".join(
                itertools.islice(itertools.cycle("123456789"), ndigits)
            ).encode()

        x = int(s)
        assert msgspec.json.decode(s) == x
        if 0 < ndigits < 20:
            assert msgspec.json.decode(b"-" + s) == -x

    @pytest.mark.parametrize("x", [2**63 - 1, 2**63, 2**63 + 1])
    def test_decode_int_19_digit_overflow_boundary(self, x):
        s = str(x).encode("utf-8")
        # Add extra trailing 0 to ensure no out-of-bounds reads
        buffer = memoryview(s + b"0")[:-1]
        assert msgspec.json.decode(buffer) == x

    @pytest.mark.parametrize("x", [-(2**63), 2**64 - 1])
    def test_decode_int_boundaries(self, x):
        s = str(x).encode()
        x2 = msgspec.json.decode(s)
        assert isinstance(x2, int)
        assert x2 == x

    @pytest.mark.parametrize(
        "x",
        [
            -(2**63) - 1,
            2**64,
            2**64 + 10**18,
            2**64 + 10**18 + 1,
            19999999999999999999,
            20000000000000000000,
            2**64 + 10**19,  # mantissa overflows to 20 digits
            2**64 + 10**19 - 1,
            -(2**64),
            -(2**64) + 10**18,
            -(2**64) + 10**18 + 1,
            -19999999999999999999,
            -20000000000000000000,
            -(2**64 + 10**19),
            -(2**64 + 10**19 - 1),
        ],
    )
    @pytest.mark.parametrize("type", [Any, int])
    def test_decode_big_int(self, x, type):
        s = str(x).encode()
        x2 = msgspec.json.decode(s, type=type)
        assert isinstance(x2, int)
        assert x2 == x

    @pytest.mark.parametrize("max_length", [None, 1000])
    def test_decode_big_int_max_length(self, max_length):
        if max_length is not None:
            try:
                orig = sys.get_int_max_str_digits()
                sys.set_int_max_str_digits(max_length)
            except AttributeError:
                # TODO: remove when 3.10 support is dropped:
                pytest.skip(reason="sys.set_int_max_str_digits is not available")

            def cleanup():
                sys.set_int_max_str_digits(orig)

            s = "1" * (max_length + 1)
        else:
            cleanup = None
            s = "1" * 4301

        try:
            with pytest.raises(
                msgspec.ValidationError, match="Integer value out of range"
            ):
                msgspec.json.decode(s, type=int)
        finally:
            if cleanup:
                cleanup()

    @pytest.mark.parametrize("s", [b"   123   ", b"   -123   "])
    def test_decode_int_whitespace(self, s):
        assert msgspec.json.decode(s) == int(s)

    @pytest.mark.parametrize("s", [b"- 123", b"-n123", b"1 2", b"12n3", b"123n"])
    def test_decode_int_malformed(self, s):
        with pytest.raises(msgspec.DecodeError):
            msgspec.json.decode(s)

    def test_decode_int_converts_to_float_if_requested(self):
        x = msgspec.json.decode(b"123", type=float)
        assert isinstance(x, float)
        assert x == 123.0
        x = msgspec.json.decode(b"-123", type=float)
        assert isinstance(x, float)
        assert x == -123.0

    def test_decode_int_type_error(self):
        with pytest.raises(msgspec.ValidationError, match="Expected `str`, got `int`"):
            msgspec.json.decode(b"123", type=str)


class TestLiteral:
    @pytest.mark.parametrize(
        "values",
        [
            (1, 2, 3),
            ("one", "two", "three"),
            (1, 2, "three", "four"),
            (1, None),
            ("one", None),
            (True,),
            (False,),
            (True, False),
            (True, 1, "yes"),
        ],
    )
    def test_literal(self, values):
        literal = Literal[values]
        dec = msgspec.json.Decoder(literal)
        for val in values:
            assert dec.decode(msgspec.json.encode(val)) == val

        for bad in ["bad", 1234]:
            with pytest.raises(msgspec.ValidationError):
                dec.decode(msgspec.json.encode(bad))

    def test_int_literal_errors(self):
        dec = msgspec.json.Decoder(Literal[1, 2, 3])

        with pytest.raises(msgspec.ValidationError, match="Invalid enum value 4"):
            dec.decode(b"4")

        with pytest.raises(msgspec.ValidationError, match="Expected `int`, got `str`"):
            dec.decode(b'"bad"')

    def test_str_literal_errors(self):
        dec = msgspec.json.Decoder(Literal["one", "two", "three"])

        with pytest.raises(msgspec.ValidationError, match="Expected `str`, got `int`"):
            dec.decode(b"4")

        with pytest.raises(msgspec.ValidationError, match="Invalid enum value 'bad'"):
            dec.decode(b'"bad"')

    def test_bool_literal_true_only(self):
        dec = msgspec.json.Decoder(Literal[True])
        assert dec.decode(b"true") is True
        with pytest.raises(msgspec.ValidationError, match="Invalid enum value False"):
            dec.decode(b"false")

    def test_bool_literal_false_only(self):
        dec = msgspec.json.Decoder(Literal[False])
        assert dec.decode(b"false") is False
        with pytest.raises(msgspec.ValidationError, match="Invalid enum value True"):
            dec.decode(b"true")

    def test_bool_literal_errors(self):
        dec = msgspec.json.Decoder(Literal[True])
        with pytest.raises(msgspec.ValidationError, match="Expected `bool`, got `int`"):
            dec.decode(b"42")
        with pytest.raises(msgspec.ValidationError, match="Expected `bool`, got `str`"):
            dec.decode(b'"hello"')
        with pytest.raises(
            msgspec.ValidationError, match="Expected `bool`, got `null`"
        ):
            dec.decode(b"null")


class TestFloat:
    @pytest.mark.parametrize("sign", ["", "-"])
    @pytest.mark.parametrize("exponent", range(-343, -306))
    @pytest.mark.parametrize(
        "mantissa",
        ["0", "1", "2", "5", "99", "1234567890123456789", "9999999999999999999"],
    )
    def test_decode_small_float_shared_paths(self, sign, exponent, mantissa):
        text = f"{sign}{mantissa}e{exponent}"
        expected = float(text).hex()
        assert msgspec.json.decode(text).hex() == expected
        assert msgspec.json.decode(text, type=float).hex() == expected
        key = next(
            iter(msgspec.json.decode(f'{{"{text}": null}}', type=dict[float, None]))
        )
        assert key.hex() == expected
        assert msgspec.convert(text, type=float, strict=False).hex() == expected
        assert msgspec.json.decode(text, type=Decimal) == Decimal(text)
        assert msgspec.json.Decoder(float_hook=str).decode(text) == text

    @pytest.mark.parametrize("sign", ["", "-"])
    @pytest.mark.parametrize("lower", [0, 1, 2, 2**51 - 1, 2**52 - 1, 2**52])
    def test_decode_subnormal_rounding_boundaries(self, sign, lower):
        # Exact decimal halfway between adjacent multiples of 2**-1074, plus
        # neighbours one decimal digit below/above it. No Decimal context rounding.
        halfway = (2 * lower + 1) * 5**1075
        for offset in [-1, 0, 1]:
            text = f"{sign}{halfway + offset}e-1075"
            expected = float(text).hex()
            assert msgspec.json.decode(text).hex() == expected
            assert msgspec.convert(text, type=float, strict=False).hex() == expected

    @pytest.mark.parametrize(
        "x",
        [
            0.1 + 0.2,
            -0.1 - 0.2,
            1.0,
            -1.0,
            sys.float_info.min,
            sys.float_info.max,
            1.0 / 3,
            2.0**-24,
            2.0**-14,
            2.0**-149,
            2.0**-126,
            sys.float_info.min / 2,
            sys.float_info.min / 10,
            sys.float_info.min / 1000,
            sys.float_info.min / 100000,
            5e-324,
            2.9802322387695312e-8,
            2.109808898695963e16,
            4.940656e-318,
            1.18575755e-316,
            2.989102097996e-312,
            9.0608011534336e15,
            4.708356024711512e18,
            9.409340012568248e18,
            1.2345678,
            5.764607523034235e39,
            1.152921504606847e40,
            2.305843009213694e40,
            4.294967294,
            4.294967295,
            4.294967296,
            4.294967297,
            4.294967298,
            1.7800590868057611e-307,
            2.8480945388892175e-306,
            2.446494580089078e-296,
            4.8929891601781557e-296,
            1.8014398509481984e16,
            3.6028797018963964e16,
            2.900835519859558e-216,
            5.801671039719115e-216,
            3.196104012172126e-27,
            9.007199254740991e15,
            9.007199254740992e15,
            3.1462737709539517e18,
        ],
    )
    def test_roundtrip_float_tricky_cases(self, x):
        """Tricky float values, many taken from
        https://github.com/ulfjack/ryu/blob/master/ryu/tests/d2s_test.cc"""
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s)
        assert x == x2

    @pytest.mark.parametrize("x", [-0.0, 0.0])
    def test_roundtrip_signed_zero(self, x):
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s)
        assert x == x2
        assert math.copysign(1.0, x) == math.copysign(1.0, x2)

    def test_decode_negative_zero_int_token_as_float(self):
        x = msgspec.json.decode(b"-0", type=float)
        assert x == 0.0
        assert math.copysign(1.0, x) == -1.0

    def test_decode_negative_zero_int_token_as_decimal(self):
        x = msgspec.json.decode(b"-0", type=decimal.Decimal)
        assert x == 0
        assert x.is_signed()

    def test_decode_negative_zero_int_token_as_dict_key(self):
        x = msgspec.json.decode(b'{"-0": 1}', type=dict[float, int])
        (key,) = x.keys()
        assert math.copysign(1.0, key) == -1.0

    def test_decode_negative_zero_int_token_untyped_is_int_zero(self):
        x = msgspec.json.decode(b"-0")
        assert x == 0
        assert isinstance(x, int)

    def test_decode_negative_zero_int_token_prefers_int_in_union(self):
        x = msgspec.json.decode(b"-0", type=float | int)
        assert type(x) is int
        assert x == 0

    def test_decode_negative_zero_int_token_prefers_signed_float_in_union(self):
        x = msgspec.json.decode(b"-0", type=Decimal | float)
        assert type(x) is float
        assert x == 0.0
        assert math.copysign(1.0, x) == -1.0

    @pytest.mark.parametrize("n", range(-15, 15))
    def test_roundtrip_float_powers_10(self, n):
        x = 10.0**n
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s)
        assert x == x2

    @pytest.mark.parametrize("n", range(-15, 14))
    def test_roundtrip_float_lots_of_middle_zeros(self, n):
        x = 1e15 + 10.0**n
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s)
        assert x == x2

    @pytest.mark.parametrize("n", range(1, 17))
    def test_roundtrip_float_integers(self, n):
        x = float("".join(itertools.islice(itertools.cycle("123456789"), n)))
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s)
        assert x == x2

    @pytest.mark.parametrize("scale", [0.0001, 1, 1000])
    @pytest.mark.parametrize("n", range(54))
    def test_roundtrip_float_powers_of_2(self, n, scale):
        x = (2.0**n) * scale
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s)
        assert x == x2

    def test_roundtrip_float_random_checks(self, rand):
        for _ in range(1000):
            x = rand.float()
            s = msgspec.json.encode(x)
            x2 = msgspec.json.decode(s)
            assert x == x2

    @pytest.mark.parametrize(
        "s",
        [
            str(2**64 - 1).encode(),  # 20 digits, no overflow
            str(2**64).encode(),  # 20 digits, overflow
            str(2**64 + 1).encode(),  # 20 digits, overflow
            str(2**68).encode(),  # 21 digits
        ],
    )
    @pytest.mark.parametrize("i", [-5, 0, 5])
    def test_decode_float_long_mantissa(self, s, i):
        if i > 0:
            s = s[:i] + b"." + s[i:]
        elif i == 0:
            s += b".0"
        else:
            s = b"0." + b"0" * (-i) + s
        x = msgspec.json.decode(s)
        x2 = msgspec.json.decode(s, type=float)
        assert float(s) == x == x2
        with pytest.raises(
            msgspec.ValidationError, match="Expected `int`, got `float`"
        ):
            msgspec.json.decode(s, type=int)

    @pytest.mark.parametrize("n", [5, 20, 300, 500])
    def test_decode_float_lots_of_leading_zeros(self, n):
        s = b"0." + b"0" * n + b"123"
        x = msgspec.json.decode(s)
        x2 = msgspec.json.decode(s, type=float)
        assert x == x2 == float(s)

    @pytest.mark.parametrize("n", [5, 20, 300, 500])
    def test_decode_float_lots_of_middle_leading_zeros(self, n):
        s = b"1." + b"0" * n + b"123"
        x = msgspec.json.decode(s)
        x2 = msgspec.json.decode(s, type=float)
        assert x == x2 == float(s)

    @pytest.mark.parametrize("prefix", [b"0", b"0.0", b"0.0001", b"123", b"123.000"])
    @pytest.mark.parametrize("e", [b"e", b"E"])
    @pytest.mark.parametrize("sign", [b"+", b"-", b""])
    @pytest.mark.parametrize("exp", [b"0", b"000", b"12", b"300"])
    def test_decode_float_with_exponent(self, prefix, e, sign, exp):
        s = prefix + e + sign + exp
        x = msgspec.json.decode(s)
        x2 = msgspec.json.decode(s, type=float)
        assert x == x2 == float(s)

    def test_decode_float_long_decimal_large_exponent(self):
        s = b"0." + b"0" * 500 + b"123e500"
        x = msgspec.json.decode(s)
        assert x == float(s)

    @pytest.mark.parametrize("s", [b"123e308", b"-123e308", b"123e50000", b"123e50000"])
    def test_decode_float_boundaries_errors(self, s):
        with pytest.raises(msgspec.ValidationError, match="Number out of range"):
            msgspec.json.decode(s)

    @pytest.mark.parametrize(
        "s",
        [
            "-2.2222222222223e-322",
            "9007199254740993.0",
            "860228122.6654514319E+90",
            "10000000000000000000",
            "10000000000000000000000000000001000000000000",
            "10000000000000000000000000000000000000000001",
            "1.1920928955078125e-07",
            (
                "9355950000000000000.0000000000000000000000000000000000184467440737095516160000"
                "018446744073709551616184467440737095516140737095516161844674407370955161600018"
                "446744073709551616600000184467440737095516161844674407370955161407370955161618"
                "446744073709551616000184467440737095516160184467440737095567445161618446744073"
                "709551614073709551616184467440737095516160001844674407370955161601844674407370"
                "955161161600018446744073709500184467440737095516160018446744073709551616001844"
                "674407370955116816446744073709551616000184407370955161601844674407370955161618"
                "446744073709551616000184467440753691075160161161600018446744073709500184467440"
                "737095516160018446744073709551616001844674407370955161618446744073709551616000"
                "1844955161618446744073709551616000184467440753691075160018446744073709"
            ),
            (
                "2.2250738585072021241887014792022203290724052827943903781430313383743510731924"
                "419468675440643256388185138218821850243806999994773301300564988410779192874134"
                "192929720097048195199306799329096904278406473168204156592672863293363047467012"
                "331685298342215274451726083585965456631928283524478778779989431077978383369915"
                "928859455521371418112845825114558431922307989750439508685941245723089173894616"
                "936837232119137365897797772328669884035639025104444303545739673370658398105542"
                "045669382465841374760715598117657387762674766591238719993190400631733470900301"
                "279018817520344719025002806127777791679839109057858400646471594381051148915428"
                "277504117468219413395246668250343130618158782937900420539237507208336669324158"
                "0002758391118854188641513168478436313080237596295773983001708984375e-308"
            ),
            "1.0000000000000006661338147750939242541790008544921875",
            "1090544144181609348835077142190",
            "2.2250738585072013e-308",
            "-92666518056446206563E3",
            "-92666518056446206563E3",
            "-42823146028335318693e-128",
            "90054602635948575728E72",
            (
                "1.0000000000000018855892087022346387017456602069175351539464355066307055836837"
                "3221972569761144603605635692374830246134201063722058e-309"
            ),
            "0e9999999999999999999999999999",
            "-2402844368454405395.2",
            "2402844368454405395.2",
            "7.0420557077594588669468784357561207962098443483187940792729600000e+59",
            "7.0420557077594588669468784357561207962098443483187940792729600000e+59",
            "-1.7339253062092163730578609458683877051596800000000000000000000000e+42",
            "-2.0972622234386619214559824785284023792871122537545728000000000000e+52",
            "-1.0001803374372191849407179462120053338028379051879898808320000000e+57",
            "-1.8607245283054342363818436991534856973992070520151142825984000000e+58",
            "-1.9189205311132686907264385602245237137907390376574976000000000000e+52",
            "-2.8184483231688951563253238886553506793085187889855201280000000000e+54",
            "-1.7664960224650106892054063261344555646357024359107788800000000000e+53",
            "-2.1470977154320536489471030463761883783915110400000000000000000000e+45",
            "-4.4900312744003159009338275160799498340862630046359789166919680000e+61",
            "1.797693134862315700000000000000001e308",
            "1.00000006e+09",
            "4.9406564584124653e-324",
            "4.9406564584124654e-324",
            "2.2250738585072009e-308",
            "2.2250738585072014e-308",
            "1.7976931348623157e308",
            "1.7976931348623158e308",
            "4503599627370496.5",
            "4503599627475352.5",
            "4503599627475353.5",
            "2251799813685248.25",
            "1125899906842624.125",
            "1125899906842901.875",
            "2251799813685803.75",
            "4503599627370497.5",
            "45035996.273704995",
            "45035996.273704985",
            (
                "0.0000000000000000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000000000000000000000000000000000000000445"
                "014771701440227211481959341826395186963909270329129604685221944964444404215389"
                "103305904781627017582829831782607924221374017287738918929105531441481564124348"
                "675997628212653465850710457376274429802596224490290377969811444461457051026631"
                "151003182879495279596682360399864792509657803421416370138126133331198987655154"
                "514403152612538132666529513060001849177663286607555958373922409899478075565940"
                "981010216121988146052587425791790000716759993441450860872056815779154359230189"
                "103349648694206140521828924314457976051636509036065141403772174422625615902446"
                "685257673724464300755133324500796506867194913776884780053099639677097589658441"
                "378944337966219939673169362804570848666132067970177289160800206986794085513437"
                "28867675409720757232455434770912461317493580281734466552734375"
            ),
            (
                "0.0000000000000000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000000000000000000000000000000000000000222"
                "507385850720088902458687608585988765042311224095946549352480256244000922823569"
                "517877588880375915526423097809504343120858773871583572918219930202943792242235"
                "598198275012420417889695713117910822610439719796040004548973919380791989360815"
                "256131133761498420432717510336273915497827315941438281362751138386040942494649"
                "422863166954291050802018159266421349966065178030950759130587198464239060686371"
                "020051087232827846788436319445158661350412234790147923695852083215976210663754"
                "016137365830441936037147783553066828345356340050740730401356029680463759185831"
                "631242245215992625464943008368518617194224176464551371354201322170313704965832"
                "101546540680353974179060225895030235019375197730309457631732108525072993050897"
                "61582519159720757232455434770912461317493580281734466552734375"
            ),
            (
                "143845666314139027352611820764223558118322784524633123116263665379036815209139"
                "419693036582863468763794815794077659918279138752713535303473835713411031060945"
                "569390082419354977279201654318268051974058035436546798544018359870131225762454"
                "556233139701832992861319612559027418772007391481806253083031653315809862498411"
                "888929828137181228878953731059903752911341543873895489475212472498306724110876"
                "448834645437669901867307840475112141480493722424080599312381693232622368309077"
                "056159757045779393298582616260425588452913412639628220212652625338938342180672"
                "795458852559611437980126909409632980505480308929973699687095125857301087740440"
                "745195384669860919821392688269207855703322826525930548119852605981316446918758"
                "669325733577952202040764549868426333992190522755661669812996741289128223168550"
                "466067127792719829000982468018631975097866573457668378425580226970891736171946"
                "604317520115884909788137047711185017157986905601606166617302905958843377601564"
                "443970505037755427769614392827809345379280384625271596601673322264644238289212"
                "394005244134682242972159388437821255870100435692424303005951748934664657772462"
                "249891975259738209522250031112418182351225107135618176937657765139002829779615"
                "620881537508915912839494571051586133448626710179749711112590927250519479287088"
                "961717975870344260801614334326215999814970060659779253557445756042922697427344"
                "363032381874773077131676339857211087495998192373246307688452867739265415001026"
                "982223940199342748237651323138921235358357356637691557265091686655361236618737"
                "895955498356671276709337290603018897622016905802535497362221166650454931695827"
                "188097569714354656446980679135870731887307570838334500409015197406832583817753"
                "126695417740666139222980134999469594150993565535565298572378215357008408956013"
                "9142231.7384750423625968754491545523922995489471381620816941686753406778438076"
                "131297804493233637590270129724669873709218168131626587547265451210905455072402"
                "670004565947865409496052607224619378706306348749917293982080264676981318986918"
                "30012167897399682179601734569071423681e-1500"
            ),
            "-2240084132271013504.131248280843119943687942846658579428",
        ],
        ids=itertools.count(),
    )
    def test_decode_float_cases_from_fastfloat(self, s):
        """Some tricky test cases from
        https://github.com/fastfloat/fast_float/blob/main/tests/basictest.cpp"""
        x = msgspec.json.decode(s.encode(), type=float)
        assert x == float(s)

    @pytest.mark.parametrize("negative", [True, False])
    def test_decode_long_float_rounds_to_zero(self, negative):
        s = b"0." + b"0" * 400 + b"1"
        if negative:
            s = b"-" + s
        x = msgspec.json.decode(s)
        assert x == 0.0
        assert (math.copysign(1.0, x) < 0) == negative

    @pytest.mark.parametrize(
        "s",
        [
            "0." + "0" * 900 + "123451e875",
            "0." + "0" * 900 + "12345" * 40 + "1e875",
            "0." + "0" * 900 + "12345" * 400 + "1e875",
            "1" * 30000 + "e-30000",
        ],
        ids=itertools.count(),
    )
    def test_decode_long_float_truncated_but_exp_brings_back_in_bounds(self, s):
        """The digits part of these would put them over the limit to inf, but
        the exponent bit brings them back in range"""
        x = msgspec.json.decode(s.encode())
        assert x == float(s)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"1.", "invalid number"),
            (b"1..", "invalid number"),
            (b"1.2.", "trailing characters"),
            (b".123", "invalid character"),
            (b"001.2", "invalid number"),
            (b"00.2", "invalid number"),
            (b"1a2", "trailing characters"),
            (b"1.e2", "invalid number"),
            (b"1.2e", "invalid number"),
            (b"1.2e+", "invalid number"),
            (b"1.2e-", "invalid number"),
            (b"1.2ea", "invalid number"),
            (b"1.2e1a", "trailing characters"),
            (b"1.2e1-2", "trailing characters"),
            (b"123 456", "trailing characters"),
            (b"123. 456", "invalid number"),
            (b"123.456 e2", "trailing characters"),
            (b"123.456e 2", "invalid number"),
        ],
    )
    def test_decode_float_malformed(self, s, error):
        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"1" * 25 + b".", "invalid number"),
            (b"1" * 25 + b".2.", "trailing characters"),
            (b"1" * 25 + b".e", "invalid number"),
            (b"1" * 25 + b".e2", "invalid number"),
            (b"1" * 25 + b".2e", "invalid number"),
            (b"1" * 25 + b".2e-", "invalid number"),
            (b"1" * 25 + b".2e+", "invalid number"),
            (b"1" * 25 + b".2ea", "invalid number"),
        ],
        ids=itertools.count(),
    )
    def test_decode_long_float_malformed(self, s, error):
        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s)

    @pytest.mark.parametrize(
        "s",
        [
            b"1e500",
            b"-1e500",
            b"123456789e301",
            b"-123456789e301",
            b"0.01e311",
            b"-0.01e311",
            b"1" * 3000 + b"e-2600",
            b"-" + b"1" * 3000 + b"e-2600",
        ],
        ids=itertools.count(),
    )
    def test_decode_float_out_of_bounds(self, s):
        with pytest.raises(msgspec.ValidationError, match="out of range"):
            msgspec.json.decode(s)

    @pytest.mark.parametrize("s", [b"1.23e3", b"1.2", b"1e2"])
    def test_decode_float_err_expected_int(self, s):
        with pytest.raises(
            msgspec.ValidationError, match="Expected `int`, got `float`"
        ):
            msgspec.json.decode(s, type=int)

    def test_float_hook_untyped(self):
        dec = msgspec.json.Decoder(float_hook=decimal.Decimal)
        res = dec.decode(b"1.33")
        assert res == decimal.Decimal("1.33")
        assert type(res) is decimal.Decimal

    def test_float_hook_typed(self):
        class Ex(msgspec.Struct):
            a: float
            b: decimal.Decimal
            c: Any
            d: Any

        class MyFloat(NamedTuple):
            x: str

        dec = msgspec.json.Decoder(Ex, float_hook=MyFloat)
        res = dec.decode(b'{"a": 1.5, "b": 1.3, "c": 1.3, "d": 123}')
        sol = Ex(1.5, decimal.Decimal("1.3"), MyFloat("1.3"), 123)
        assert res == sol

    def test_float_hook_error(self):
        def float_hook(val):
            raise ValueError("Oh no!")

        class Ex(msgspec.Struct):
            a: float
            b: Any

        dec = msgspec.json.Decoder(Ex, float_hook=float_hook)
        assert dec.decode(b'{"a": 1.5, "b": 2}') == Ex(a=1.5, b=2)
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(b'{"a": 1.5, "b": 2.5}')
        assert "Oh no!" in str(rec.value)
        assert "at `$.b`" in str(rec.value)


class TestDecimal:
    """Most decimal tests are in test_common.py, the ones here are for json
    specific behaviors"""

    def test_decimal_to_number_keeps_precision(self):
        enc = msgspec.json.Encoder(decimal_format="number")
        msg = enc.encode(Decimal("1.3000"))
        assert msg == b"1.3000"

    @pytest.mark.parametrize("decimal_format", ["string", "number", str, float])
    def test_decimal_dict_keys_encoded_as_strings(self, decimal_format):
        """JSON object keys must be strings, whatever `decimal_format` says
        about values"""
        enc = msgspec.json.Encoder(decimal_format=decimal_format)
        msg = enc.encode({Decimal("1.5"): 1})
        assert msg == b'{"1.5":1}'
        res = msgspec.json.decode(msg, type=dict[Decimal, int])
        assert res == {Decimal("1.5"): 1}

    @pytest.mark.parametrize(
        "msg",
        [
            "123",
            "-123",
            "1e3",
            "-1e3",
            "1.0100",
            "-1.0100",
            "0.123456789123456789123456789",
            "-0.123456789123456789123456789",
            "123456789123456789123456789",
            "-123456789123456789123456789",
        ],
    )
    def test_decimal_from_number_keeps_precision(self, msg):
        res = msgspec.json.decode(msg, type=Decimal)
        sol = Decimal(msg)
        assert res == sol
        assert str(res) == str(sol)  # check trailing 0s

    @pytest.mark.parametrize(
        "msg",
        [
            "123_",
            "123_45",
            "123._",
            "123.",
            "123.45_",
            "123.45_6",
            "123456789123456789123456789_",
            "123456789123456789123456789.",
            "0.123456789123456789123456789_",
        ],
    )
    def test_decimal_from_number_still_errors_on_invalid_number(self, msg):
        """Check that decimal strings that `decimal.Decimal` will happily parse
        but aren't valid JSON still error as invalid JSON"""
        Decimal(msg)
        with pytest.raises(msgspec.DecodeError) as rec:
            msgspec.json.decode(msg)

        # not ValidationError, a subclass
        assert type(rec.value) is msgspec.DecodeError
        assert "JSON is malformed" in str(rec.value)

    def test_decimal_from_number_priority(self):
        posint = "123"
        negint = "-123"
        bigint = "123456789" * 3
        double = "123.45"
        extdouble = "123." + ("123456789" * 3)

        cases = [
            (posint, Decimal, Decimal),
            (negint, Decimal, Decimal),
            (bigint, Decimal, Decimal),
            (double, Decimal, Decimal),
            (extdouble, Decimal, Decimal),
            (posint, Decimal | int, int),
            (negint, Decimal | int, int),
            (bigint, Decimal | int, int),
            (double, Decimal | int, Decimal),
            (extdouble, Decimal | int, Decimal),
            (posint, Decimal | float, float),
            (negint, Decimal | float, float),
            (bigint, Decimal | float, float),
            (double, Decimal | float, float),
            (extdouble, Decimal | float, float),
            (posint, Decimal | int | float, int),
            (negint, Decimal | int | float, int),
            (bigint, Decimal | int | float, int),
            (double, Decimal | int | float, float),
            (extdouble, Decimal | int | float, float),
        ]

        for msg, request_type, out_type in cases:
            out = msgspec.json.decode(msg, type=request_type)
            assert type(out) is out_type

    @pytest.mark.parametrize(
        "dec_value",
        [
            "NaN",
            "nan",
            "sNaN",
            "snan",
            "Infinity",
            "infinity",
            "-Infinity",
            "-infinity",
            "inf",
            "-inf",
        ],
    )
    def test_Encoder_encode_decimal_number_infinite(self, dec_value):
        enc = msgspec.json.Encoder(decimal_format="number")
        dec_num = decimal.Decimal(dec_value)
        with pytest.raises(ValueError, match="non-finite"):
            enc.encode(dec_num)


class TestSequences:
    @pytest.mark.parametrize("x", [[], [1], [1, "two", False]])
    @pytest.mark.parametrize("type", [list, set, frozenset, tuple])
    def test_roundtrip_sequence(self, x, type):
        x = type(x)
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s, type=type)
        assert x == x2
        assert isinstance(x2, type)

    @pytest.mark.parametrize(
        "s, x",
        [
            (b"[\t\n\r ]", []),
            (b"[\t\n 1\r ]", [1]),
            (b"[ 1\n ,\t  2\r  ]", [1, 2]),
            (b" \t [\n 1 ,  2 \t ]\r  ", [1, 2]),
        ],
    )
    @pytest.mark.parametrize("type", [list, set, frozenset, tuple])
    def test_decode_sequence_ignores_whitespace(self, s, x, type):
        x2 = msgspec.json.decode(s, type=type)
        assert isinstance(x2, type)
        assert type(x) == type(x2)

    def test_decode_typed_list(self):
        dec = msgspec.json.Decoder(list[int])
        assert dec.decode(b"[]") == []
        assert dec.decode(b"[1]") == [1]
        assert dec.decode(b"[1,2]") == [1, 2]

    def test_decode_typed_set(self):
        dec = msgspec.json.Decoder(set[int])
        assert dec.decode(b"[]") == set()
        assert dec.decode(b"[1]") == {1}
        assert dec.decode(b"[1,2]") == {1, 2}

    def test_decode_typed_frozenset(self):
        dec = msgspec.json.Decoder(frozenset[int])
        assert dec.decode(b"[]") == frozenset()
        assert dec.decode(b"[1]") == frozenset({1})
        assert dec.decode(b"[1,2]") == frozenset({1, 2})

    @pytest.mark.parametrize("type", [set, frozenset, set[list[int]]])
    def test_decode_unhashable_item(self, type):
        """JSON arrays decode as lists, which can't be added to a set. This
        should raise a `ValidationError`, not a bare `TypeError`."""
        with pytest.raises(
            msgspec.ValidationError,
            match=r"Expected a hashable value, got `list` - at `\$\[0\]`",
        ):
            msgspec.json.decode(b"[[1, 2]]", type=type)

    def test_decode_typed_vartuple(self):
        dec = msgspec.json.Decoder(tuple[int, ...])
        assert dec.decode(b"[]") == ()
        assert dec.decode(b"[1]") == (1,)
        assert dec.decode(b"[1,2]") == (
            1,
            2,
        )

    @pytest.mark.parametrize("type", [list[int], set[int], tuple[int, ...]])
    @pytest.mark.parametrize("bad_index", [0, 9, 10, 91, 1234])
    def test_decode_typed_list_wrong_element_type(self, type, bad_index):
        dec = msgspec.json.Decoder(type)
        data = [1] * (bad_index + 1)
        data[bad_index] = "oops"
        msg = msgspec.json.encode(data)
        err_msg = rf"Expected `int`, got `str` - at `\$\[{bad_index}\]`"
        with pytest.raises(msgspec.ValidationError, match=err_msg):
            dec.decode(msg)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"[", "truncated"),
            (b"[1", "truncated"),
            (b"[,]", "invalid character"),
            (b"[, 1]", "invalid character"),
            (b"[1, ]", "trailing comma in array"),
            (b"[1, 2 3]", r"expected ',' or ']'"),
        ],
    )
    @pytest.mark.parametrize("type", [list, set, tuple, tuple[int, int, int]])
    def test_decode_sequence_malformed(self, s, error, type):
        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=type)

    def test_decode_fixtuple_any(self):
        dec = msgspec.json.Decoder(tuple[Any, Any, Any])
        x = (1, "two", False)
        res = dec.decode(b'[1, "two", false]')
        assert res == x
        with pytest.raises(
            msgspec.ValidationError, match="Expected `array`, got `int`"
        ):
            dec.decode(b"1")
        with pytest.raises(
            msgspec.ValidationError, match="Expected `array` of length 3"
        ):
            dec.decode(b'[1, "two"]')

    def test_decode_fixtuple_typed(self):
        dec = msgspec.json.Decoder(tuple[int, str, bool])
        x = (1, "two", False)
        res = dec.decode(b'[1, "two", false]')
        assert res == x
        with pytest.raises(msgspec.ValidationError, match="Expected `bool`"):
            dec.decode(b'[1, "two", "three"]')
        with pytest.raises(
            msgspec.ValidationError, match="Expected `array` of length 3"
        ):
            dec.decode(b'[1, "two"]')


class TestNamedTuple:
    """Most tests are in `test_common`, this just tests some JSON peculiarities"""

    @pytest.mark.parametrize(
        "s, x",
        [(b"[\t\n\r ]", ()), (b"   [  1  ,  2  ]   ", (1, 2))],
    )
    def test_decode_namedtuple_ignores_whitespace(self, s, x):
        class Test(NamedTuple):
            a: int = 0
            b: int = 1

        x2 = msgspec.json.decode(s, type=Test)
        assert x2 == Test(*x)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"[", "truncated"),
            (b"[1", "truncated"),
            (b"[,]", "invalid character"),
            (b"[, 1]", "invalid character"),
            (b"[1, ]", "trailing comma in array"),
            (b"[1, 2 3]", r"expected ',' or ']'"),
        ],
    )
    def test_decode_namedtuple_malformed(self, s, error):
        class Test(NamedTuple):
            a: int
            b: int

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test)

    def test_namedtuple_like(self):
        # This is not exactly a `NamedTuple`, but it passed the check:
        class FieldsNotTuple(tuple):
            _fields = ["a", "b"]
            _default_fields = {}

        class NotSequenceFields(tuple):
            _fields = 1

        class MissingDefaults(tuple):
            _fields = ("a", "b")

        class NotTupleSubclass:
            _fields = ("a", "b")
            _default_fields = {}

        # It used to crash:
        for klass in (
            FieldsNotTuple,
            NotSequenceFields,
            MissingDefaults,
            NotTupleSubclass,
        ):
            with pytest.raises(msgspec.ValidationError, match=klass.__name__):
                msgspec.json.decode(b"[1, 2]", type=klass)

    @pytest.mark.skipif(not hasattr(sys, "getrefcount"), reason="needs refcounts")
    def test_namedtuple_like_fields_not_tuple_no_leak(self):
        class FieldsNotTuple(tuple):
            _fields = ["a", "b"]

        fields = FieldsNotTuple._fields
        msgspec.json.Decoder(FieldsNotTuple)
        before = sys.getrefcount(fields)
        for _ in range(10):
            msgspec.json.Decoder(FieldsNotTuple)
        assert sys.getrefcount(fields) == before


class TestDict:
    def test_encode_dict_raises_non_string_or_numeric_keys(self):
        with pytest.raises(
            TypeError,
            match="Only dicts with str-like or number-like keys are supported",
        ):
            msgspec.json.encode({"a": 1, (1, 2): "bad"})

    @pytest.mark.parametrize("x", [{}, {"a": 1}, {"a": 1, "b": 2}])
    def test_roundtrip_dict(self, x):
        s = msgspec.json.encode(x)
        x2 = msgspec.json.decode(s)
        assert x == x2
        assert json.loads(s) == x

    def test_decode_any_dict(self):
        x = msgspec.json.decode(b'{"a": 1, "b": "two", "c": false}')
        assert x == {"a": 1, "b": "two", "c": False}

    @pytest.mark.parametrize(
        "s, x",
        [
            (b"{\t\n\r }", {}),
            (b'{\t\n\r "a"    :     1}', {"a": 1}),
            (b'{ "a"\t : 1 \n, "b": \r 2  }', {"a": 1, "b": 2}),
            (b'   { "a"\t : 1 \n, "b": \r 2  }   ', {"a": 1, "b": 2}),
        ],
    )
    def test_decode_dict_ignores_whitespace(self, s, x):
        x2 = msgspec.json.decode(s)
        assert x == x2

    def test_decode_dict_wrong_element_type(self):
        dec = msgspec.json.Decoder(dict[str, int])
        with pytest.raises(
            msgspec.ValidationError, match=r"Expected `int`, got `str` - at `\$\[...\]`"
        ):
            dec.decode(b'{"a": "bad"}')

    def test_decode_dict_literal_key(self):
        dec = msgspec.json.Decoder(dict[Literal["a", "b"], int])
        assert dec.decode(b'{"a": 1, "b": 2}') == {"a": 1, "b": 2}

        with pytest.raises(msgspec.ValidationError, match="Invalid enum value 'c'"):
            dec.decode(b'{"a": 1, "c": 2}')

    def test_decode_dict_enum_key(self):
        dec = msgspec.json.Decoder(dict[FruitStr, int])
        assert dec.decode(b'{"apple": 1, "banana": 2}') == {
            FruitStr.APPLE: 1,
            FruitStr.BANANA: 2,
        }

        with pytest.raises(
            msgspec.ValidationError, match="Invalid enum value 'carrot'"
        ):
            dec.decode(b'{"apple": 1, "carrot": 2}')

    def test_decode_dict_str_key_constraints(self):
        dec = msgspec.json.Decoder(
            dict[Annotated[str, msgspec.Meta(min_length=3)], int]
        )
        assert dec.decode(b'{"abc": 1, "def": 2}') == {"abc": 1, "def": 2}

        with pytest.raises(
            msgspec.ValidationError, match="Expected `str` of length >= 3"
        ):
            dec.decode(b'{"a": 1}')

    @pytest.mark.parametrize("length", [3, 32, 33])
    @pytest.mark.skipif(
        hasattr(sys.flags, "gil") and not sys.flags.gil,
        reason="cache is disabled without GIL",
    )
    def test_decode_dict_string_cache(self, length):
        key = "x" * length
        msg = [{key: 1}, {key: 2}, {key: 3}]
        res = msgspec.json.decode(msgspec.json.encode(msg))
        assert msg == res
        ids = {id(k) for d in res for k in d.keys()}
        if length > 32:
            assert len(ids) == 3
        else:
            assert len(ids) == 1

    def test_decode_dict_string_cache_ascii_only(self):
        """Short non-ascii strings aren't cached"""
        s = "123 á 456"
        msg = [{s: 1}, {s: 2}, {s: 3}]
        res = msgspec.json.decode(msgspec.json.encode(msg))
        ids = {id(k) for d in res for k in d.keys()}
        assert len(ids) == 3

    @pytest.mark.parametrize(
        "key",
        [
            1,
            1.5,
            FruitInt.APPLE,
            FruitStr.APPLE,
            uuid.uuid4(),
            datetime.datetime.now(),
            datetime.date.today(),
            datetime.datetime.now().time(),
            datetime.timedelta(1.5),
            b"test",
            Decimal("1.5"),
        ],
    )
    def test_roundtrip_dict_key_types(self, key):
        msg = {key: 100}
        sol = msgspec.json.encode(msgspec.to_builtins(msg, str_keys=True))
        res = msgspec.json.encode(msg)
        assert res == sol

        msg2 = msgspec.json.decode(sol, type=dict[type(key), int])
        assert msg == msg2

    def test_encode_dict_plain_enum_str_key(self):
        # Regression: a plain `enum.Enum` with str values, used as a dict key.
        # json.encode previously raised "Only dicts with str-like or
        # number-like keys are supported", even though `dict[FruitStr, int]` is
        # an accepted decode type and both msgpack and to_builtins handle it.
        msg = {FruitStr.APPLE: 1, FruitStr.BANANA: 2}

        res = msgspec.json.encode(msg)
        assert res == b'{"apple":1,"banana":2}'

        # JSON must agree with the msgpack encoder and with to_builtins.
        expected = {"apple": 1, "banana": 2}
        assert msgspec.msgpack.decode(msgspec.msgpack.encode(msg)) == expected
        assert msgspec.to_builtins(msg, str_keys=True) == expected

        # Full round-trip through the accepted decode type.
        assert msgspec.json.decode(res, type=dict[FruitStr, int]) == msg

    def test_encode_dict_plain_enum_str_key_nested(self):
        # The same must hold when the dict is nested inside a Struct field.
        class Rec(msgspec.Struct):
            fruits: dict[FruitStr, int]

        rec = Rec(fruits={FruitStr.APPLE: 5})
        res = msgspec.json.encode(rec)
        assert res == b'{"fruits":{"apple":5}}'
        assert msgspec.json.decode(res, type=Rec) == rec

    def test_encode_dict_plain_int_enum_key(self):
        # A plain Enum with int values (not IntEnum) must keep round-tripping.
        class IntVals(enum.Enum):
            A = 1
            B = 2

        msg = {IntVals.A: 9, IntVals.B: 8}
        res = msgspec.json.encode(msg)
        assert res == b'{"1":9,"2":8}'
        assert msgspec.json.decode(res, type=dict[IntVals, int]) == msg

    def test_decode_dict_int_enum_key(self):
        dec = msgspec.json.Decoder(dict[FruitInt, int])
        assert dec.decode(b'{"-1": 10, "2": 20}') == {
            FruitInt.APPLE: 10,
            FruitInt.BANANA: 20,
        }

        with pytest.raises(msgspec.ValidationError, match="Invalid enum value 3"):
            dec.decode(b'{"-1": 1, "3": 2}')

    @pytest.mark.parametrize("x", [-(2**63), 2**64 - 1])
    def test_encode_dict_int_key(self, x):
        msg = {-(2**63): "a", 0: "b", 2**64 - 1: "c"}
        s = msgspec.json.encode(msg)
        assert s == b'{"-9223372036854775808":"a","0":"b","18446744073709551615":"c"}'

        for x in [-(2**63) - 1, 2**64]:
            s = msgspec.json.encode({x: "a"})
            assert s == f'{{"{x}":"a"}}'.encode()

    def test_decode_dict_int_key(self):
        msg = {-(2**63): "a", 0: "b", 2**64 - 1: "c"}
        buf = msgspec.json.encode(msg)
        res = msgspec.json.decode(buf, type=dict[int, str])
        assert res == msg

    @pytest.mark.parametrize("s", ['""', '"-"', '"a"', '"-a"', '"01"', '"1a"'])
    def test_decode_dict_int_key_malformed(self, s):
        bad = ("{%s: 1}" % s).encode("utf-8")
        with pytest.raises(msgspec.ValidationError, match="Expected `int`, got `str`"):
            msgspec.json.decode(bad, type=dict[int, int])

    @pytest.mark.parametrize("x", [-(2**63) - 1, 2**64, 2**65])
    def test_decode_dict_big_int(self, x):
        msg = {str(x): 1}
        buf = msgspec.json.encode(msg)
        res = msgspec.json.decode(buf, type=dict[int, int])
        assert res == {x: 1}
        assert type(list(res)[0]) is int

    def test_decode_dict_int_key_constraints(self):
        dec = msgspec.json.Decoder(dict[Annotated[int, msgspec.Meta(ge=3)], int])
        assert dec.decode(b'{"4": 1, "5": 2}') == {4: 1, 5: 2}

        with pytest.raises(msgspec.ValidationError, match="Expected `int` >= 3"):
            dec.decode(b'{"2": 1}')

    def test_decode_dict_int_literal_key(self):
        dec = msgspec.json.Decoder(dict[Literal[-1, 2], int])
        assert dec.decode(b'{"-1": 10, "2": 20}') == {-1: 10, 2: 20}

        with pytest.raises(msgspec.ValidationError, match="Invalid enum value 3"):
            dec.decode(b'{"-1": 10, "3": 20}')

    def test_encode_dict_float_key(self):
        msg = {
            1.5: 1,
            -1.5: 2,
            0.0: 3,
            float("-inf"): 4,
            float("inf"): 5,
            float("nan"): 6,
        }
        sol = msgspec.json.encode({str(k): v for k, v in msg.items()})
        res = msgspec.json.encode(msg)
        assert res == sol

    def test_decode_dict_float_key(self):
        msg = {"1.5": 1, "inf": 2, "-inf": 3, "0": 4, "-1.5e12": 5, "123": 6}
        buf = msgspec.json.encode(msg)
        sol = {float(k): v for k, v in msg.items()}
        res = msgspec.json.decode(buf, type=dict[float, int])
        assert res == sol

    def test_decode_dict_int_or_float_key(self):
        buf = b'{"1.5": "a", "123": "b"}'
        sol = {1.5: "a", 123: "b"}
        res = msgspec.json.decode(buf, type=dict[int | float, str])
        assert res == sol
        assert type(list(res.keys())[-1]) is int

    def test_encode_dict_str_subclass_key(self):
        class mystr(str):
            pass

        msg = msgspec.json.encode({mystr("test"): 1})
        assert msg == b'{"test":1}'

    def test_encode_dict_custom_key(self):
        class Custom:
            def __init__(self, value):
                self.value = value

        msg = msgspec.json.encode(
            {Custom("a"): 1, Custom("b"): 2}, enc_hook=lambda x: x.value
        )
        assert msg == b'{"a":1,"b":2}'

        def enc_hook(x):
            raise TypeError("Oh no!")

        with pytest.raises(TypeError):
            msgspec.json.encode({Custom("x"): 1}, enc_hook=enc_hook)

    @emscripten_stack_limited
    def test_encode_dict_custom_key_recursion_error(self):
        class Custom:
            def __init__(self, value):
                self.value = value

        with pytest.raises(RecursionError):
            msgspec.json.encode({Custom("x"): 1}, enc_hook=lambda x: x)

    def test_decode_dict_custom_key(self):
        class Custom:
            def __init__(self, value):
                self.value = value

            def __hash__(self):
                return hash(self.value)

            def __eq__(self, other):
                return self.value == other.value

        def dec_hook(typ, obj):
            if typ == Custom:
                return Custom(obj)
            raise NotImplementedError

        msg = b'{"a":1,"b":2}'

        obj = msgspec.json.decode(msg, type=dict[Custom, int], dec_hook=dec_hook)
        assert obj == {Custom("a"): 1, Custom("b"): 2}

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"{", "truncated"),
            (b'{"a"', "truncated"),
            (b"{,}", "object keys must be strings"),
            (b"{:}", "object keys must be strings"),
            (b"{1: 2}", "object keys must be strings"),
            (b'{"a": 1, }', "trailing comma in object"),
            (b'{"a": 1, "b" 2}', "expected ':'"),
            (b'{"a": 1, "b": 2  "c"}', r"expected ',' or '}'"),
        ],
    )
    @pytest.mark.parametrize("type", [dict, Any])
    def test_decode_dict_malformed(self, s, error, type):
        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=type)

    def test_encode_dict_order_escape(self):
        msg = {"test\nkey": 1, "another\t\rkey": 2}
        res = msgspec.json.encode(msg, order="deterministic")
        sol = b'{"another\\t\\rkey":2,"test\\nkey":1}'
        assert res == sol


class TestTypedDict:
    """Most tests are in `test_common`, this just tests some JSON peculiarities"""

    @pytest.mark.parametrize(
        "s, x",
        [
            (b"{\t\n\r }", {}),
            (b'{\t\n\r "a"    :     1}', {"a": 1}),
            (b'{ "a"\t : 1 \n, "b": \r 2  }', {"a": 1, "b": 2}),
            (b'   { "a"\t : 1 \n, "b": \r 2  }   ', {"a": 1, "b": 2}),
        ],
    )
    def test_decode_typeddict_ignores_whitespace(self, s, x):
        class Test(TypedDict, total=False):
            a: int
            b: int

        x2 = msgspec.json.decode(s, type=Test)
        assert x == x2

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"{", "truncated"),
            (b'{"a"', "truncated"),
            (b"{,}", "object keys must be strings"),
            (b"{:}", "object keys must be strings"),
            (b"{1: 2}", "object keys must be strings"),
            (b'{"a": 1, }', "trailing comma in object"),
            (b'{"a": 1, "b" 2}', "expected ':'"),
            (b'{"a": 1, "b": 2  "c"}', r"expected ',' or '}'"),
        ],
    )
    def test_decode_typeddict_malformed(self, s, error):
        class Test(TypedDict, total=False):
            a: int
            b: int

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test)


class TestDataclass:
    """Most tests are in `test_common`, this just tests some JSON peculiarities"""

    @pytest.mark.parametrize(
        "s, x",
        [
            (b"{\t\n\r }", {}),
            (b'{\t\n\r "a"    :     1}', {"a": 1}),
            (b'{ "a"\t : 1 \n, "b": \r 2  }', {"a": 1, "b": 2}),
            (b'   { "a"\t : 1 \n, "b": \r 2  }   ', {"a": 1, "b": 2}),
        ],
    )
    def test_decode_dataclass_ignores_whitespace(self, s, x):
        @dataclass
        class Test:
            a: int = -1
            b: int = -2

        x2 = msgspec.json.decode(s, type=Test)
        assert x2 == Test(**x)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"{", "truncated"),
            (b'{"a"', "truncated"),
            (b"{,}", "object keys must be strings"),
            (b"{:}", "object keys must be strings"),
            (b"{1: 2}", "object keys must be strings"),
            (b'{"a": 1, }', "trailing comma in object"),
            (b'{"a": 1, "b" 2}', "expected ':'"),
            (b'{"a": 1, "b": 2  "c"}', r"expected ',' or '}'"),
        ],
    )
    def test_decode_typeddict_malformed(self, s, error):
        @dataclass
        class Test:
            a: int
            b: int

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test)


class TestStruct:
    @pytest.mark.parametrize("tag", [False, "Test", 123])
    def test_encode_empty_struct(self, tag):
        class Test(msgspec.Struct, tag=tag):
            pass

        s = msgspec.json.encode(Test())
        if tag:
            expected = msgspec.json.encode({"type": tag})
            assert s == expected
        else:
            assert s == b"{}"

    @pytest.mark.parametrize("tag", [False, "Test", 123])
    def test_encode_one_field_struct(self, tag):
        class Test(msgspec.Struct, tag=tag):
            a: int

        s = msgspec.json.encode(Test(a=1))
        if tag:
            expected = msgspec.json.encode({"type": tag, "a": 1})
            assert s == expected
        else:
            assert s == b'{"a":1}'

    @pytest.mark.parametrize("tag", [False, "Test", 123])
    def test_encode_two_field_struct(self, tag):
        class Test(msgspec.Struct, tag=tag):
            a: int
            b: str

        s = msgspec.json.encode(Test(a=1, b="two"))
        if tag:
            expected = msgspec.json.encode({"type": tag, "a": 1, "b": "two"})
            assert s == expected
        else:
            assert s == b'{"a":1,"b":"two"}'

    def test_decode_struct(self):
        dec = msgspec.json.Decoder(Person)
        msg = b'{"first": "harry", "last": "potter", "age": 13, "prefect": false}'
        x = dec.decode(msg)
        assert x == Person("harry", "potter", 13, False)

        # one for struct, one for output of getattr, and one for getrefcount
        assert sys.getrefcount(x.first) <= 3

        with pytest.raises(
            msgspec.ValidationError, match="Expected `object`, got `int`"
        ):
            dec.decode(b"1")

    def test_decode_struct_field_wrong_type(self):
        dec = msgspec.json.Decoder(Person)

        msg = b'{"first": "harry", "last": "potter", "age": "bad"}'
        with pytest.raises(
            msgspec.ValidationError, match=r"Expected `int`, got `str` - at `\$.age`"
        ):
            dec.decode(msg)

    def test_decode_struct_missing_fields(self):
        bad = b'{"first": "harry", "last": "potter"}'
        with pytest.raises(
            msgspec.ValidationError, match="Object missing required field `age`"
        ):
            msgspec.json.decode(bad, type=Person)

        bad = b"{}"
        with pytest.raises(
            msgspec.ValidationError, match="Object missing required field `first`"
        ):
            msgspec.json.decode(bad, type=Person)

        bad = b'[{"first": "harry", "last": "potter"}]'
        with pytest.raises(
            msgspec.ValidationError,
            match=r"Object missing required field `age` - at `\$\[0\]`",
        ):
            msgspec.json.decode(bad, type=list[Person])

    def test_decode_struct_fields_mixed_order(self):
        class Test(msgspec.Struct):
            a: int
            b: int
            c: int
            d: int

        sol = Test(0, 1, 2, 3)

        dec = msgspec.json.Decoder(Test)

        pairs = list(zip("abcdef", range(6)))

        for data in itertools.permutations(pairs):
            msg = msgspec.json.encode(dict(data))
            res = dec.decode(msg)
            assert res == sol

    @pytest.mark.parametrize(
        "extra",
        [
            None,
            False,
            True,
            1,
            2.0,
            "three",
            [1, 2],
            {"a": 1},
        ],
    )
    def test_decode_struct_ignore_extra_fields(self, extra):
        dec = msgspec.json.Decoder(Person)

        a = msgspec.json.encode(
            {
                "extra1": extra,
                "first": "harry",
                "extra2": extra,
                "last": "potter",
                "age": 13,
                "extra3": extra,
            }
        )
        res = dec.decode(a)
        assert res == Person("harry", "potter", 13)

    def test_decode_struct_defaults_missing_fields(self):
        dec = msgspec.json.Decoder(Person)

        a = b'{"first": "harry", "last": "potter", "age": 13}'
        res = dec.decode(a)
        assert res == Person("harry", "potter", 13)
        assert res.prefect is False

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"{", "truncated"),
            (b'{"first"', "truncated"),
            (b"{,}", "object keys must be strings"),
            (b"{:}", "object keys must be strings"),
            (b"{1: 2}", "object keys must be strings"),
            (b'{"age": 13, }', "trailing comma in object"),
            (b'{"age": 13, "first" "harry"}', "expected ':'"),
            (b'{"age": 13, "first": "harry"  "c"}', r"expected ',' or '}'"),
        ],
    )
    def test_decode_struct_malformed(self, s, error):
        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Person)

    @pytest.mark.parametrize("array_like", [False, True])
    def test_struct_gc_maybe_untracked_on_decode(self, array_like):
        class Test(msgspec.Struct, array_like=array_like):
            x: Any
            y: Any
            z: tuple = ()

        enc = msgspec.json.Encoder()
        dec = msgspec.json.Decoder(list[Test])

        ts = [
            Test(1, 2),
            Test(3, "hello"),
            Test([], []),
            Test({}, {}),
            Test(None, None, ()),
        ]
        a, b, c, d, e = dec.decode(enc.encode(ts))
        assert not gc.is_tracked(a)
        assert not gc.is_tracked(b)
        assert gc.is_tracked(c)
        assert gc.is_tracked(d)
        assert not gc.is_tracked(e)

    @pytest.mark.parametrize("array_like", [False, True])
    def test_struct_gc_false_always_untracked_on_decode(self, array_like):
        class Test(msgspec.Struct, array_like=array_like, gc=False):
            x: Any
            y: Any

        dec = msgspec.json.Decoder(list[Test])

        ts = [
            Test(1, 2),
            Test([], []),
            Test({}, {}),
        ]
        for obj in dec.decode(msgspec.json.encode(ts)):
            assert not gc.is_tracked(obj)

    def test_struct_recursive_definition(self):
        enc = msgspec.json.Encoder()
        dec = msgspec.json.Decoder(Node)

        x = Node(Node(Node(), Node(Node())))
        s = enc.encode(x)
        res = dec.decode(s)
        assert res == x

    @pytest.mark.parametrize("tag", ["Test", 0, 2**63 - 1, -(2**63)])
    def test_decode_tagged_struct(self, tag):
        class Test(msgspec.Struct, tag=tag):
            a: int
            b: int

        dec = msgspec.json.Decoder(Test)

        # Test decode with and without tag
        for msg in [
            {"a": 1, "b": 2},
            {"type": tag, "a": 1, "b": 2},
            {"a": 1, "type": tag, "b": 2},
        ]:
            res = dec.decode(msgspec.json.encode(msg))
            assert res == Test(1, 2)

        # Tag incorrect type
        for bad in [False, 123.456]:
            with pytest.raises(msgspec.ValidationError) as rec:
                dec.decode(msgspec.json.encode({"type": bad}))
            assert f"Expected `{type(tag).__name__}`" in str(rec.value)
            assert "`$.type`" in str(rec.value)

        # Tag incorrect value
        bad = -3 if isinstance(tag, int) else "bad"
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(msgspec.json.encode({"type": bad}))
        assert f"Invalid value {bad!r}" in str(rec.value)
        assert "`$.type`" in str(rec.value)

    @pytest.mark.parametrize("tag", ["Test", 123, -123])
    def test_decode_tagged_empty_struct(self, tag):
        class Test(msgspec.Struct, tag=tag):
            pass

        dec = msgspec.json.Decoder(Test)

        # Tag missing
        res = dec.decode(msgspec.json.encode({}))
        assert res == Test()

        # Tag present
        res = dec.decode(msgspec.json.encode({"type": tag}))
        assert res == Test()

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"{", "truncated"),
            (b'{"type"', "truncated"),
            (b"{,}", "object keys must be strings"),
            (b"{:}", "object keys must be strings"),
            (b"{1: 2}", "object keys must be strings"),
            (b'{"type": "Test1", }', "trailing comma in object"),
            (b'{"type": "Test1", "a" 1}', "expected ':'"),
            (b'{"type": "Test1", "a": 1 "b"}', r"expected ',' or '}'"),
            (b'{"type": nulp}', r"invalid character"),
            (b'{"type": "nulp}', r"truncated"),
            (b'{"a": 1, }', "trailing comma in object"),
            (b'{"a": 1, "b" 1}', "expected ':'"),
            (b'{"a": 1 "b"}', r"expected ',' or '}'"),
        ],
    )
    def test_decode_struct_tag_malformed(self, s, error):
        class Test1(msgspec.Struct, tag=True):
            a: int
            b: int

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test1)

    @pytest.mark.parametrize("ndigits", range(19))
    @pytest.mark.parametrize("negative", [False, True])
    def test_decode_tagged_struct_int_tag(self, ndigits, negative):
        if ndigits == 0:
            s = b"0"
        else:
            s = "".join(
                itertools.islice(itertools.cycle("123456789"), ndigits)
            ).encode()

        tag = int(s)
        if negative:
            tag = -tag

        class Test(msgspec.Struct, tag=tag):
            x: int

        t = Test(1)
        msg = msgspec.json.encode(t)
        assert msgspec.json.decode(msg, type=Test) == t

    def test_decode_tagged_struct_int_tag_uint64_always_invalid(self):
        """Uint64 values aren't currently valid tag values, but we still want
        to raise a good error message."""

        class Test(msgspec.Struct, tag=123):
            pass

        with pytest.raises(msgspec.ValidationError) as rec:
            msgspec.json.decode(msgspec.json.encode({"type": 2**64 - 1}), type=Test)
        assert f"Invalid value {2**64 - 1}" in str(rec.value)
        assert "`$.type`" in str(rec.value)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b'{"type": 00}', "invalid number"),
            (b'{"type": -n123}', "invalid character"),
            (b'{"type": 123n}', "expected ',' or '}'"),
            (b'{"type": 123.}', "invalid number"),
            (b'{"type": 123.n}', "invalid number"),
            (b'{"type": 123e}', "invalid number"),
            (b'{"type": 123en}', "invalid number"),
            (b'{"type": 123, }', "trailing comma in object"),
            (b'{"type": 123, "a" 1}', "expected ':'"),
            (b'{"type": 123, "a": 1 "b"}', "expected ',' or '}'"),
            (b'{"type": nulp}', "invalid character"),
            (b'{"type": "bad}', "truncated"),
            (b'{"type": bad}', "invalid character"),
        ],
    )
    def test_decode_struct_int_tag_malformed(self, s, error):
        class Test1(msgspec.Struct, tag=123):
            a: int
            b: int

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test1)


class TestStructUnion:
    """Most functionality is tested in `test_common.py:TestStructUnion`, this only
    checks for malformed inputs and whitespace handling"""

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"{", "truncated"),
            (b'{"type"', "truncated"),
            (b"{,}", "object keys must be strings"),
            (b"{:}", "object keys must be strings"),
            (b"{1: 2}", "object keys must be strings"),
            (b'{"type": "Test1", }', "trailing comma in object"),
            (b'{"type": "Test1", "a" 1}', "expected ':'"),
            (b'{"type": "Test1", "a": 1 "b"}', r"expected ',' or '}'"),
            (b'{"type": nulp}', r"invalid character"),
            (b'{"a": 1, }', "trailing comma in object"),
            (b'{"a": 1, "b" 1}', "expected ':'"),
            (b'{"a": 1 "b"}', r"expected ',' or '}'"),
        ],
    )
    def test_decode_struct_union_malformed(self, s, error):
        class Test1(msgspec.Struct, tag=True):
            a: int
            b: int

        class Test2(msgspec.Struct, tag=True):
            pass

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test1 | Test2)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b'{"type": 00}', "invalid number"),
            (b'{"type": -n123}', "invalid character"),
            (b'{"type": 123n}', "expected ',' or '}'"),
            (b'{"type": 123.}', "invalid number"),
            (b'{"type": 123.n}', "invalid number"),
            (b'{"type": 123e}', "invalid number"),
            (b'{"type": 123en}', "invalid number"),
            (b'{"type": 123, }', "trailing comma in object"),
            (b'{"type": 123, "a" 1}', "expected ':'"),
            (b'{"type": 123, "a": 1 "b"}', "expected ',' or '}'"),
            (b'{"type": nulp}', "invalid character"),
            (b'{"type": "bad}', "truncated"),
            (b'{"type": bad}', "invalid character"),
        ],
    )
    def test_decode_struct_union_int_tag_malformed(self, s, error):
        class Test1(msgspec.Struct, tag=-123):
            a: int
            b: int

        class Test2(msgspec.Struct, tag=123):
            pass

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test1 | Test2)

    @pytest.mark.parametrize(
        "s",
        [
            b'  {  "type"  :  "Test1"  ,  "a"  :  1  ,  "b"  :  2  }  ',
            b'  {  "a"  :  1  ,  "type"  :  "Test1"  ,  "b"  :  2  }  ',
            b'  {  "a"  :  1  ,  "b"  :  2  ,  "type"  :  "Test1"  }  ',
        ],
    )
    def test_decode_struct_union_ignores_whitespace(self, s):
        class Test1(msgspec.Struct, tag=True):
            a: int
            b: int

        class Test2(msgspec.Struct, tag=True):
            pass

        res = msgspec.json.decode(s, type=Test1 | Test2)
        assert res == Test1(1, 2)

    @pytest.mark.parametrize(
        "s",
        [
            b'  {  "type"  :  -123  ,  "a"  :  1  ,  "b"  :  2  }  ',
            b'  {  "a"  :  1  ,  "type"  :  -123  ,  "b"  :  2  }  ',
            b'  {  "a"  :  1  ,  "b"  :  2  ,  "type"  :  -123  }  ',
        ],
    )
    def test_decode_struct_union_int_tag_ignores_whitespace(self, s):
        class Test1(msgspec.Struct, tag=-123):
            a: int
            b: int

        class Test2(msgspec.Struct, tag=123):
            pass

        res = msgspec.json.decode(s, type=Test1 | Test2)
        assert res == Test1(1, 2)


class TestStructArray:
    @pytest.mark.parametrize("tag", [False, True])
    def test_encode_empty_struct(self, tag):
        class Test(msgspec.Struct, array_like=True, tag=tag):
            pass

        s = msgspec.json.encode(Test())
        if tag:
            assert s == b'["Test"]'
        else:
            assert s == b"[]"

    @pytest.mark.parametrize("tag", [False, True])
    def test_encode_one_field_struct(self, tag):
        class Test(msgspec.Struct, array_like=True, tag=tag):
            a: int

        s = msgspec.json.encode(Test(a=1))
        if tag:
            assert s == b'["Test",1]'
        else:
            assert s == b"[1]"

    @pytest.mark.parametrize("tag", [False, True])
    def test_encode_two_field_struct(self, tag):
        class Test(msgspec.Struct, array_like=True, tag=tag):
            a: int
            b: str

        s = msgspec.json.encode(Test(a=1, b="two"))
        if tag:
            assert s == b'["Test",1,"two"]'
        else:
            assert s == b'[1,"two"]'

    def test_struct_array_like(self):
        dec = msgspec.json.Decoder(PersonArray)

        x = PersonArray(first="harry", last="potter", age=13)
        a = msgspec.json.encode(x)
        assert msgspec.json.encode(("harry", "potter", 13, False)) == a
        assert dec.decode(a) == x

        with pytest.raises(
            msgspec.ValidationError, match="Expected `array`, got `int`"
        ):
            dec.decode(b"1")

        # Wrong field type
        bad = msgspec.json.encode(("harry", "potter", "thirteen"))
        with pytest.raises(
            msgspec.ValidationError, match=r"Expected `int`, got `str` - at `\$\[2\]`"
        ):
            dec.decode(bad)

        # Missing fields
        bad = msgspec.json.encode(("harry", "potter"))
        with pytest.raises(
            msgspec.ValidationError,
            match="Expected `array` of at least length 3, got 2",
        ):
            dec.decode(bad)

        bad = msgspec.json.encode(())
        with pytest.raises(
            msgspec.ValidationError,
            match="Expected `array` of at least length 3, got 0",
        ):
            dec.decode(bad)

        # Extra fields ignored
        dec2 = msgspec.json.Decoder(list[PersonArray])
        msg = msgspec.json.encode(
            [
                ("harry", "potter", 13, False, 1, 2, 3, 4),
                ("ron", "weasley", 13, False, 5, 6),
            ]
        )
        res = dec2.decode(msg)
        assert res == [
            PersonArray("harry", "potter", 13),
            PersonArray("ron", "weasley", 13),
        ]

        # Defaults applied
        res = dec.decode(msgspec.json.encode(("harry", "potter", 13)))
        assert res == PersonArray("harry", "potter", 13)
        assert res.prefect is False

    def test_struct_map_and_array_like_messages_cant_mix(self):
        array_msg = msgspec.json.encode(("harry", "potter", 13))
        map_msg = msgspec.json.encode({"first": "harry", "last": "potter", "age": 13})
        sol = Person("harry", "potter", 13)
        array_sol = PersonArray("harry", "potter", 13)

        dec = msgspec.json.Decoder(Person)
        array_dec = msgspec.json.Decoder(PersonArray)

        assert array_dec.decode(array_msg) == array_sol
        assert dec.decode(map_msg) == sol
        with pytest.raises(
            msgspec.ValidationError, match="Expected `object`, got `array`"
        ):
            dec.decode(array_msg)
        with pytest.raises(
            msgspec.ValidationError, match="Expected `array`, got `object`"
        ):
            array_dec.decode(map_msg)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"[", "truncated"),
            (b"[1", "truncated"),
            (b"[,]", "invalid character"),
            (b"[, 1]", "invalid character"),
            (b"[1, ]", "trailing comma in array"),
            (b"[1, 2 3]", r"expected ',' or ']'"),
        ],
    )
    def test_decode_struct_array_like_malformed(self, s, error):
        class Point(msgspec.Struct, array_like=True):
            x: int
            y: int
            z: int

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Point)

    @pytest.mark.parametrize("tag", ["Test", 123])
    def test_decode_tagged_struct(self, tag):
        class Test(msgspec.Struct, tag=tag, array_like=True):
            a: int
            b: int
            c: int = 0

        dec = msgspec.json.Decoder(Test)

        # Decode with tag
        res = dec.decode(msgspec.json.encode([tag, 1, 2]))
        assert res == Test(1, 2)
        res = dec.decode(msgspec.json.encode([tag, 1, 2, 3]))
        assert res == Test(1, 2, 3)

        # Trailing fields ignored
        res = dec.decode(msgspec.json.encode([tag, 1, 2, 3, 4]))
        assert res == Test(1, 2, 3)

        # Missing required field errors
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(msgspec.json.encode([tag, 1]))
        assert "Expected `array` of at least length 3, got 2" in str(rec.value)

        # Tag missing
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(msgspec.json.encode([]))
        assert "Expected `array` of at least length 3, got 0" in str(rec.value)

        # Tag incorrect type
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(msgspec.json.encode([123.456, 2, 3]))
        assert f"Expected `{type(tag).__name__}`" in str(rec.value)
        assert "`$[0]`" in str(rec.value)

        # Tag incorrect value
        bad = 0 if isinstance(tag, int) else "bad"
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(msgspec.json.encode([bad, 1, 2]))
        assert f"Invalid value {bad!r}" in str(rec.value)
        assert "`$[0]`" in str(rec.value)

        # Field incorrect type correct index
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(msgspec.json.encode([tag, "a", 2]))
        assert "Expected `int`, got `str`" in str(rec.value)
        assert "`$[1]`" in str(rec.value)

    @pytest.mark.parametrize("tag", ["Test", 123])
    def test_decode_tagged_empty_struct(self, tag):
        class Test(msgspec.Struct, tag=tag, array_like=True):
            pass

        dec = msgspec.json.Decoder(Test)

        # Decode with tag
        res = dec.decode(msgspec.json.encode([tag, 1, 2]))
        assert res == Test()

        # Tag missing
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(msgspec.json.encode([]))
        assert "Expected `array` of at least length 1, got 0" in str(rec.value)


class TestStructArrayUnion:
    """Most functionality is tested in `test_common.py:TestStructUnion`, this
    only checks for malformed inputs and whitespace handling"""

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"[,]", "invalid character"),
            (b"[, 1]", "invalid character"),
            (b"[nulp]", "invalid character"),
            (b'["Test1", nulp]', "invalid character"),
            (b"[", "truncated"),
            (b'["Test1', "truncated"),
            (b'["Test1"', "truncated"),
            (b'["Test1",', "truncated"),
            (b'["Test1]', "truncated"),
            (b'["Test1", ]', "trailing comma in array"),
            (b'["Test1" g', r"expected ',' or ']'"),
            (b'["Test1", 1 g', r"expected ',' or ']'"),
            (b'["Test1", 2 3]', r"expected ',' or ']'"),
        ],
    )
    def test_decode_struct_array_like_union_malformed(self, s, error):
        class Test1(msgspec.Struct, tag=True, array_like=True):
            x: int
            y: int
            z: int

        class Test2(msgspec.Struct, tag=True, array_like=True):
            pass

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test1 | Test2)

    @pytest.mark.parametrize(
        "s, error",
        [
            (b"[,]", "invalid character"),
            (b"[, 1]", "invalid character"),
            (b"[nulp]", "invalid character"),
            (b"[123, nulp]", "invalid character"),
            (b"[", "truncated"),
            (b"[123.n,", "invalid number"),
            (b"[123en,", "invalid number"),
            (b"[123", "truncated"),
            (b"[123,", "truncated"),
            (b"[123, ]", "trailing comma in array"),
            (b"[123 g", r"expected ',' or ']'"),
            (b"[123, 1 g", r"expected ',' or ']'"),
        ],
    )
    def test_decode_struct_array_like_union_int_tag_malformed(self, s, error):
        class Test1(msgspec.Struct, tag=123, array_like=True):
            x: int
            y: int
            z: int

        class Test2(msgspec.Struct, tag=-123, array_like=True):
            pass

        with pytest.raises(msgspec.DecodeError, match=error):
            msgspec.json.decode(s, type=Test1 | Test2)

    def test_decode_struct_array_union_ignores_whitespace(self):
        s = b'  [  "Test1"  ,  1  ,  2  ]  '

        class Test1(msgspec.Struct, tag=True, array_like=True):
            a: int
            b: int

        class Test2(msgspec.Struct, tag=True, array_like=True):
            pass

        res = msgspec.json.decode(s, type=Test1 | Test2)
        assert res == Test1(1, 2)

    def test_decode_struct_array_union_int_tag_ignores_whitespace(self):
        s = b"  [  123  ,  1  ,  2  ]  "

        class Test1(msgspec.Struct, tag=123, array_like=True):
            a: int
            b: int

        class Test2(msgspec.Struct, tag=-123, array_like=True):
            pass

        res = msgspec.json.decode(s, type=Test1 | Test2)
        assert res == Test1(1, 2)


class TestRaw:
    def test_encode_raw(self):
        b = b'{"x":1}'
        r = msgspec.Raw(b)
        assert msgspec.json.encode(r) == b
        assert msgspec.json.encode({"y": r}) == b'{"y":{"x":1}}'

    def test_decode_raw_field(self):
        class Test(msgspec.Struct):
            x: int
            y: msgspec.Raw

        s = b'{"x": 1, "y": [1, 2, 3]  }'
        res = msgspec.json.decode(s, type=Test)
        assert res.x == 1
        assert bytes(res.y) == b"[1, 2, 3]"

    def test_decode_raw_optional_field(self):
        default = msgspec.Raw()

        class Test(msgspec.Struct):
            x: int
            y: msgspec.Raw = default

        s = b'{"x": 1, "y": [1, 2, 3]  }'
        res = msgspec.json.decode(s, type=Test)
        assert res.x == 1
        assert bytes(res.y) == b"[1, 2, 3]"

        s = b'{"x": 1}'
        res = msgspec.json.decode(s, type=Test)
        assert res.x == 1
        assert res.y is default

    def test_decode_raw_malformed_data(self):
        class Test(msgspec.Struct):
            x: int
            y: msgspec.Raw

        s = b'{"x": 1, "y": [1, 2,]}'
        with pytest.raises(msgspec.DecodeError, match="malformed"):
            msgspec.json.decode(s, type=Test)

    def test_decode_raw_invalid_utf8(self):
        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            msgspec.json.decode(b'"\xff"', type=msgspec.Raw)

    def test_decode_raw_is_view(self):
        s = b'   {"x": 1}   '
        r = msgspec.json.decode(s, type=msgspec.Raw)
        assert bytes(r) == b'{"x": 1}'
        assert r.copy() is not r  # actual copy indicates a view

    @pytest.mark.parametrize("wrap", [False, True])
    def test_decode_raw_from_str(self, wrap):
        msg = '[{"x": 1}]' if wrap else '{"x": 1}'
        c = sys.getrefcount(msg)
        if wrap:
            [r] = msgspec.json.decode(msg, type=list[msgspec.Raw])
        else:
            r = msgspec.json.decode(msg, type=msgspec.Raw)
        assert bytes(r) == b'{"x": 1}'
        # Raw holds a ref to the original str
        assert sys.getrefcount(msg) <= c + 1
        del r
        assert sys.getrefcount(msg) == c

    def test_raw_in_union_works_but_doesnt_change_anything(self):
        class Test(msgspec.Struct):
            x: int | str | msgspec.Raw

        r = msgspec.json.decode(b'{"x": 1}', type=Test)
        assert r == Test(1)

    def test_raw_can_be_mixed_with_custom_type(self):
        class Test(msgspec.Struct):
            x: Custom | msgspec.Raw

        def dec_hook(typ, obj):
            assert typ is Custom
            return typ(*obj)

        res = msgspec.json.decode(b'{"x": [1, 2]}', type=Test, dec_hook=dec_hook)
        assert res == Test(Custom(1, 2))

    def test_struct_broken_annotations(self):
        class BrokenAnnotations(msgspec.Struct):
            x: int

        BrokenAnnotations.__annotations__ = {}

        with pytest.raises(TypeError, match="__annotations__"):
            msgspec.json.decode(b'{"x": 1}', type=BrokenAnnotations)


class TestFormat:
    @pytest.mark.parametrize(
        "msg",
        [
            b"null",
            b"false",
            b"true",
            b"  true  \n",
            b"1",
            b"   \n1\t\r",
            b"1.5",
            b'"abc"',
            b'  \t"abc"  \n\t',
            b"[]",
            b"[ \t  ]",
            b"[1]",
            b"[1, 2]",
            b"{}",
            b"{  }",
            b'{"a": 1}',
            b'{"a": 1, "b": 2}',
            b'{"a": {"x": 1, "y": [1, false]}, "b": ["foo", []]}',
            b'\n{   "a"    :    \t[   1,    \t\n\r  2]\n}    ',
        ],
    )
    @pytest.mark.parametrize("indent", [-1, 0, 2, 4])
    def test_format(self, msg, indent):
        if indent > 0:
            kwargs = {"separators": None, "indent": indent}
        elif indent == 0:
            kwargs = {"separators": None, "indent": None}
        elif indent < 0:
            kwargs = {"separators": (",", ":"), "indent": None}
        sol = json.dumps(json.loads(msg), **kwargs).encode()
        res = msgspec.json.format(msg, indent=indent)

        assert res == sol

    def test_format_escaped_key(self):
        msg = rb'{ "a\u0062\"" : 1 }'
        assert msgspec.json.format(msg, indent=-1) == rb'{"a\u0062\"":1}'

    def test_format_str(self):
        assert msgspec.json.format("[1,     2]", indent=0) == "[1, 2]"

    def test_format_invalid_utf8(self):
        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            msgspec.json.format(b'{"a": ["\xff"]}')

    def test_format_bad_calls(self):
        with pytest.raises(TypeError):
            msgspec.json.format(1)

        with pytest.raises(TypeError):
            msgspec.json.format(b"[]", indent=None)

        with pytest.raises(TypeError):
            msgspec.json.format(b"[]", 2)

        with pytest.raises(TypeError):
            msgspec.json.format(b"[]", bad=2)

    @pytest.mark.parametrize(
        "msg, err",
        [
            (b"nulx", "invalid character"),
            (b"trux", "invalid character"),
            (b"falsx", "invalid character"),
            (b"x1", "invalid character"),
            (b"1.", "invalid number"),
            (b"1x", "trailing characters"),
            (b'"abc', "truncated"),
            (b'"\\u00cz 123"', "invalid character in unicode escape"),
            (b"[", "truncated"),
            (b"[1", "truncated"),
            (b"[,]", "invalid character"),
            (b"[, 1]", "invalid character"),
            (b"[1, ]", "trailing comma in array"),
            (b"[1, 2 3]", r"expected ',' or ']'"),
            (b"{", "truncated"),
            (b'{"a"', "truncated"),
            (b"{,}", "expected '\"'"),
            (b"{:}", "expected '\"'"),
            (b"{1: 2}", "expected '\"'"),
            (b'{"a": 1, }', "trailing comma in object"),
            (b'{"a": 1, "b" 2}', "expected ':'"),
            (b'{"a": 1, "b": 2  "c"}', r"expected ',' or '}'"),
        ],
    )
    def test_format_malformed(self, msg, err):
        with pytest.raises(msgspec.DecodeError, match=err):
            msgspec.json.format(msg)

    @pytest.mark.parametrize("msg", [b"[1]", b'{"a":1}', b"[[1]]"])
    @pytest.mark.parametrize("indent", [sys.maxsize, sys.maxsize - 1, sys.maxsize - 2])
    def test_format_large_indent_overflow(self, msg, indent):
        with pytest.raises((MemoryError, OverflowError)):
            msgspec.json.format(msg, indent=indent)

    @pytest.mark.parametrize("msg", [b"[]", b"{}"])
    @pytest.mark.parametrize("indent", [sys.maxsize, -sys.maxsize - 1])
    def test_format_extreme_indent_empty_containers(self, msg, indent):
        assert msgspec.json.format(msg, indent=indent) == msg


class DupInner(msgspec.Struct):
    a: int


class DupOuter(msgspec.Struct):
    inner: DupInner
    items: list[DupInner] = []


class DupKey:
    """A dict key type decoded by a ``dec_hook``. Instances only compare equal
    by identity, and can't be converted to ``str``."""

    def __init__(self, name):
        self.name = name

    def __str__(self):
        raise RuntimeError("DupKey can't be converted to str")

    __repr__ = __str__


class DupValue:
    def __init__(self, value):
        self.value = value


class DupColor(enum.Enum):
    RED = "red"
    BLUE = "blue"


class DupNum(enum.IntEnum):
    ONE = 1
    TWO = 2


class DupPS(msgspec.Struct):
    a: int = 0
    b: Any = None
    c: Union[DupValue, None] = None


class DupPTD(TypedDict, total=False):
    a: int
    b: Any
    c: Union[DupValue, None]


@dataclass
class DupPDC:
    a: int = 0
    b: Any = None
    c: Union[DupValue, None] = None


class DupNT(NamedTuple):
    a: int
    b: Any


class DupWide(msgspec.Struct):
    count: int = 0
    other: int = 0


class DupWideTD(TypedDict, total=False):
    count: int
    other: int


@dataclass
class DupWideDC:
    count: int = 0
    other: int = 0


class DupTagA(msgspec.Struct, tag=True):
    x: int = 0


class DupTagB(msgspec.Struct, tag=True):
    y: int = 0


DupTagged = Union[DupTagA, DupTagB]


class DupIntTagA(msgspec.Struct, tag=1, tag_field="kind"):
    x: int = 0


class DupIntTagB(msgspec.Struct, tag=2, tag_field="kind"):
    y: int = 0


class DupArrA(msgspec.Struct, tag=True, array_like=True):
    x: int


class DupArrB(msgspec.Struct, tag=True, array_like=True):
    y: int


class DupGcOmit(msgspec.Struct, rename="camel", gc=False, omit_defaults=True):
    field_one: int = 0
    field_two: list[int] = []


def dup_message(key, path=None):
    suffix = "" if path is None else f" - at `{path}`"
    return f"Object contains duplicate key `{key}`{suffix}"


def dup_attrs_class():
    attrs = pytest.importorskip("attrs")

    @attrs.define
    class DupPA:
        a: int = 0
        b: Any = None
        c: Union[DupValue, None] = None

    return DupPA


def dup_dec_hook(typ, obj):
    if typ is DupKey:
        return DupKey(obj)
    if typ is DupValue:
        return DupValue(obj)
    raise NotImplementedError


@pytest.fixture
def constant_hash():
    """Give every member name the same hash, forcing worst-case collisions"""
    set_hash = msgspec._core._testing_dupkeys_constant_hash
    previous = set_hash(True)
    try:
        yield
    finally:
        set_hash(previous)


class TestForbidDuplicateKeys:
    """Tests for ``forbid_duplicate_keys=True``"""

    @staticmethod
    def decode(msg, type=Any, *, use_function=False, forbid=True, **kwargs):
        if use_function:
            return msgspec.json.decode(
                msg, type=type, forbid_duplicate_keys=forbid, **kwargs
            )
        return msgspec.json.Decoder(
            type, forbid_duplicate_keys=forbid, **kwargs
        ).decode(msg)

    @classmethod
    def error(cls, msg, type=Any, **kwargs):
        """The error message from both entry points (which must agree)"""
        out = []
        for use_function in [False, True]:
            with pytest.raises(msgspec.DecodeError) as rec:
                cls.decode(msg, type, use_function=use_function, **kwargs)
            out.append((rec.type, str(rec.value)))
        assert out[0] == out[1]
        return out[0]

    @classmethod
    def check_dup(cls, msg, type=Any, key="a", path=None, **kwargs):
        """Assert both entry points reject `msg` with exactly the duplicate
        key error for `key` (at `path`)"""
        typ, text = cls.error(msg, type, **kwargs)
        assert typ is msgspec.ValidationError
        assert text == dup_message(key, path)

    # ---- options ----

    def test_decoder_attribute(self):
        assert msgspec.json.Decoder().forbid_duplicate_keys is False
        dec = msgspec.json.Decoder(forbid_duplicate_keys=True)
        assert dec.forbid_duplicate_keys is True
        with pytest.raises(AttributeError):
            dec.forbid_duplicate_keys = False

    def test_option_truthiness(self):
        msg = b'{"a": 1, "a": 2}'
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.decode(msg, forbid_duplicate_keys=1)
        with pytest.raises(msgspec.ValidationError):
            msgspec.json.Decoder(forbid_duplicate_keys=[0]).decode(msg)
        assert msgspec.json.decode(msg, forbid_duplicate_keys=0) == {"a": 2}
        assert msgspec.json.Decoder(forbid_duplicate_keys="").decode(msg) == {"a": 2}

    def test_option_truth_conversion_error(self):
        class Bad:
            def __bool__(self):
                raise ZeroDivisionError("bad bool")

        with pytest.raises(ZeroDivisionError, match="bad bool"):
            msgspec.json.decode(b"{}", forbid_duplicate_keys=Bad())
        with pytest.raises(ZeroDivisionError, match="bad bool"):
            msgspec.json.Decoder(forbid_duplicate_keys=Bad())

    def test_option_must_be_keyword(self):
        with pytest.raises(TypeError):
            msgspec.json.Decoder(Any, True, None, None, True)

    def test_function_extra_keyword_still_rejected(self):
        with pytest.raises(TypeError, match="Extra keyword arguments"):
            msgspec.json.decode(b"{}", forbid_duplicate_keys=True, bad=1)
        with pytest.raises(TypeError, match="Extra keyword arguments"):
            msgspec.json.decode(b"{}", type=Any, strict=True, dec_hook=None, bad=1)

    # ---- option off ----

    @pytest.mark.parametrize("use_function", [False, True])
    def test_off_keeps_last_wins(self, use_function):
        class S(msgspec.Struct):
            a: int

        class TD(TypedDict):
            a: int

        @dataclass
        class DC:
            a: int

        msg = b'{"a": 1, "x": 1, "a": 2, "x": 2}'
        for typ, expected in [
            (Any, {"a": 2, "x": 2}),
            (dict[str, int], {"a": 2, "x": 2}),
            (S, S(2)),
            (TD, {"a": 2}),
            (DC, DC(2)),
        ]:
            res = self.decode(msg, typ, use_function=use_function, forbid=False)
            assert res == expected

    def test_off_nested_ignored_duplicates_accepted(self):
        class S(msgspec.Struct):
            count: int

        msg = b'{"count": 1, "x": {"a": 1, "a": 2}, "x": [{"b": 1, "b": 2}]}'
        assert self.decode(msg, S, forbid=False) == S(1)
        assert msgspec.json.decode(msg, type=S) == S(1)

    @pytest.mark.parametrize("strict", [True, False])
    @pytest.mark.parametrize(
        "typ",
        [Any, dict[str, int], dict[int, int], DupPS, DupPTD, DupPDC, msgspec.Raw],
    )
    def test_off_matches_default(self, typ, strict):
        """Explicitly passing False is the same as the default, through every
        entry point, buffer type and strict mode."""
        msgs = [
            b'{"a": 1, "a": 2}',
            b'{"1": 1, "1": "x"}',
            b'{"a": 1, "b": {"c": 1, "c": 2}, "\\u0061": 3}',
            b'{"a" 1}',
            b'{"a": 1,}',
            b"[1, 2]",
        ]

        def run(func, arg):
            try:
                res = func(arg)
                if isinstance(res, msgspec.Raw):
                    res = bytes(res)
                return ("ok", res)
            except Exception as exc:
                return ("err", type(exc), str(exc))

        default = msgspec.json.Decoder(typ, strict=strict, dec_hook=dup_dec_hook)
        off = msgspec.json.Decoder(
            typ, strict=strict, dec_hook=dup_dec_hook, forbid_duplicate_keys=False
        )
        for msg in msgs:
            for arg in [msg, bytearray(msg), memoryview(msg), msg.decode()]:
                assert run(default.decode, arg) == run(off.decode, arg)
                assert run(
                    lambda b: msgspec.json.decode(
                        b, type=typ, strict=strict, dec_hook=dup_dec_hook
                    ),
                    arg,
                ) == run(
                    lambda b: msgspec.json.decode(
                        b,
                        type=typ,
                        strict=strict,
                        dec_hook=dup_dec_hook,
                        forbid_duplicate_keys=False,
                    ),
                    arg,
                )
            lines = msg + b"\n" + msg + b"\n"
            for arg in [lines, bytearray(lines), memoryview(lines), lines.decode()]:
                assert run(default.decode_lines, arg) == run(off.decode_lines, arg)

    # ---- untyped / dict ----

    def test_untyped_root(self):
        self.check_dup(b'{"a": 1, "b": 2, "a": 3}')

    def test_untyped_ok(self):
        msg = b'{"a": 1, "b": {"a": 2, "b": 3}, "c": [{"a": 1}, {"a": 2}]}'
        assert self.decode(msg) == msgspec.json.decode(msg)
        assert self.decode(b"{}") == {}
        assert self.decode(b'{"": 1, "a": 2}') == {"": 1, "a": 2}

    def test_untyped_nested(self):
        self.check_dup(b'{"x": {"y": {"a": 1, "a": 2}}}', path="$[...][...]")

    def test_untyped_array_of_objects(self):
        self.check_dup(b'[{"a": 1}, {"b": 1}, {"a": 1, "a": 2}]', path="$[2]")

    def test_empty_name(self):
        self.check_dup(b'{"": 1, "": 2}', key="")
        self.check_dup(b'{"": 1, "b": {"": 1, "": 2}}', DupWide, key="", path="$['b']")

    def test_sibling_objects_with_same_keys_accepted(self):
        msg = b'[{"a": 1, "b": 2}, {"a": 3, "b": 4}]'
        assert self.decode(msg) == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]

    @pytest.mark.parametrize("n", [1, 7, 8, 9, 10, 16, 17, 33, 1000])
    def test_inline_to_table_transition(self, n):
        """Objects of every size around the inline -> table promotion, with a
        repeat of every earlier name, in plain and escaped spellings."""
        names = [f"k{i}" for i in range(n)]
        obj = {k: i for i, k in enumerate(names)}
        msg = msgspec.json.encode(obj)
        assert self.decode(msg) == obj
        assert self.decode(msg, DupWide) == DupWide()
        for i in sorted({0, n // 2, n - 1}):
            self.check_dup(msg[:-1] + b',"k%d":0}' % i, key=f"k{i}")
            esc = "".join(f"\\u{ord(ch):04x}" for ch in f"k{i}")
            self.check_dup(msg[:-1] + f',"{esc}":0}}'.encode(), DupWide, key=f"k{i}")

    @pytest.mark.parametrize(
        "msg, key",
        [
            (b'{"a": 1, "\\u0061": 2}', "a"),
            (b'{"\\u0061": 1, "a": 2}', "a"),
            (b'{"\\u0061": 1, "\\u0061": 2}', "a"),
            (b'{"a\\"b": 1, "a\\u0022b": 2}', 'a"b'),
            (b'{"\\/": 1, "/": 2}', "/"),
            # non-ascii: escaped vs raw utf-8
            ('{"é": 1, "\\u00e9": 2}'.encode(), "é"),
            # surrogate pairs vs raw 4 byte utf-8
            ('{"\U0001f600": 1, "\\ud83d\\ude00": 2}'.encode(), "\U0001f600"),
            ('{"\\ud83d\\ude00": 1, "\\uD83D\\uDE00": 2}'.encode(), "\U0001f600"),
        ],
    )
    @pytest.mark.parametrize("typ", [Any, dict[str, int], DupWide, msgspec.Raw])
    def test_escaped_spellings(self, msg, key, typ):
        self.check_dup(msg, typ, key=key)

    def test_different_keys_with_escapes_accepted(self):
        msg = '{"a": 1, "\\u0062": 2, "\\u00e9": 3, "è": 4, "\\ud83d\\ude00": 5}'
        assert self.decode(msg.encode()) == {
            "a": 1,
            "b": 2,
            "é": 3,
            "è": 4,
            "\U0001f600": 5,
        }

    def test_typed_dict_nested_values(self):
        self.check_dup(
            b'{"x": [{"a": 1, "a": 2}]}', dict[str, list[dict]], path="$[...][0]"
        )

    def test_decode_lines(self):
        dec = msgspec.json.Decoder(forbid_duplicate_keys=True)
        assert dec.decode_lines(b'{"a": 1}\n{"a": 2}\n') == [{"a": 1}, {"a": 2}]
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode_lines(b'{"a": 1}\n{"a": 1, "a": 2}\n')
        assert str(rec.value) == dup_message("a", "$[1]")

    # ---- typed dict keys: names are compared before conversion ----

    @pytest.mark.parametrize("strict", [True, False])
    @pytest.mark.parametrize(
        "typ, msg, expected",
        [
            # distinct names that convert to equal keys are not duplicates
            (dict[int, int], b'{"0": 1, "-0": 2}', {0: 2}),
            (dict[float, int], b'{"1": 1, "1.0": 2}', {1.0: 2}),
            (dict[float, int], b'{"0": 1, "-0.0": 2}', {0.0: 2}),
            (dict[Decimal, int], b'{"1.0": 1, "1.00": 2}', {Decimal("1.0"): 2}),
            (
                dict[uuid.UUID, int],
                b'{"9b4a6bd5-6e36-4e5c-8ee1-37c3a1cbf2ad": 1, '
                b'"9B4A6BD5-6E36-4E5C-8EE1-37C3A1CBF2AD": 2}',
                {uuid.UUID("9b4a6bd5-6e36-4e5c-8ee1-37c3a1cbf2ad"): 2},
            ),
            (
                dict[datetime.datetime, int],
                b'{"2020-01-01T00:00:00Z": 1, "2020-01-01T00:00:00+00:00": 2}',
                {datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc): 2},
            ),
            (
                dict[datetime.timedelta, int],
                b'{"PT1S": 1, "PT1.0S": 2}',
                {datetime.timedelta(seconds=1): 2},
            ),
        ],
    )
    def test_typed_keys_distinct_names_not_duplicates(self, typ, msg, expected, strict):
        for use_function in [False, True]:
            res = self.decode(msg, typ, use_function=use_function, strict=strict)
            assert res == expected

    @pytest.mark.parametrize(
        "typ, msg, expected",
        [
            (dict[float, int], b'{"1": 1, "1.0": 2}', {1.0: 2}),
            (dict[datetime.datetime, int], b'{"0": 1, "0.0": 2}', None),
            (dict[datetime.timedelta, int], b'{"1": 1, "1.0": 2}', None),
            (dict[int, int], b'{"1": 1, "1.0": 2}', {1: 2}),
        ],
    )
    def test_lax_key_coercion_distinct_names_not_duplicates(self, typ, msg, expected):
        res = self.decode(msg, typ, strict=False)
        assert len(res) == 1
        if expected is not None:
            assert res == expected

    @pytest.mark.parametrize("strict", [True, False])
    @pytest.mark.parametrize(
        "typ, name",
        [
            (dict[str, int], "a"),
            (dict[int, int], "1"),
            (dict[float, int], "NaN"),
            (dict[float, int], "1.5"),
            (dict[Decimal, int], "NaN"),
            (dict[uuid.UUID, int], "9b4a6bd5-6e36-4e5c-8ee1-37c3a1cbf2ad"),
            (dict[DupColor, int], "red"),
            (dict[DupNum, int], "1"),
            (dict[Literal["x", "y"], int], "x"),
            (dict[Literal[1, 2], int], "2"),
            (dict[bytes, int], "AQI="),
            (dict[memoryview, int], "AQI="),
            (dict[datetime.datetime, int], "2020-01-01T00:00:00Z"),
            (dict[datetime.date, int], "2020-01-01"),
            (dict[datetime.time, int], "12:00:00"),
            (dict[datetime.timedelta, int], "PT1S"),
            (dict[DupKey, int], "k"),
        ],
    )
    def test_typed_keys_equal_names_are_duplicates(self, typ, name, strict):
        """Equal names are refused even when the converted keys compare
        unequal (NaN, keys equal only by identity), and the error names the
        JSON member, never the converted key."""
        msg = f'{{"{name}": 1, "{name}": 2}}'.encode()
        self.check_dup(msg, typ, key=name, strict=strict, dec_hook=dup_dec_hook)
        esc = "".join(f"\\u{ord(ch):04x}" for ch in name)
        msg = f'{{"{name}": 1, "{esc}": 2}}'.encode()
        self.check_dup(msg, typ, key=name, strict=strict, dec_hook=dup_dec_hook)

    def test_nonreflexive_keys_accepted_when_distinct(self):
        res = self.decode(b'{"NaN": 1, "nan": 2}', dict[float, int])
        assert len(res) == 2
        res = self.decode(b'{"NaN": 1, "nan": 2}', dict[Decimal, int])
        assert len(res) == 2
        # distinct names, equal keys
        res = self.decode(b'{"Infinity": 1, "inf": 2}', dict[Decimal, int])
        assert res == {Decimal("Infinity"): 2}

    def test_custom_keys(self):
        res = self.decode(b'{"a": 1, "b": 2}', dict[DupKey, int], dec_hook=dup_dec_hook)
        assert sorted(k.name for k in res) == ["a", "b"]

    def test_dec_hook_not_called_for_repeated_key(self):
        calls = []

        def dec_hook(typ, obj):
            calls.append(obj)
            return DupKey(obj)

        for use_function in [False, True]:
            del calls[:]
            with pytest.raises(msgspec.ValidationError) as rec:
                self.decode(
                    b'{"a": 1, "b": 2, "a": 3}',
                    dict[DupKey, int],
                    use_function=use_function,
                    dec_hook=dec_hook,
                )
            assert str(rec.value) == dup_message("a")
            assert calls == ["a", "b"]

    def test_typed_key_conversion_error_before_repeat_wins(self):
        typ, text = self.error(b'{"x": 1, "x": 2}', dict[int, int])
        assert typ is msgspec.ValidationError
        assert text.startswith("Expected `int`")

    @pytest.mark.skipif(
        not hasattr(__import__("builtins"), "frozendict"),
        reason="frozendict requires Python 3.15",
    )
    def test_frozendict(self):
        frozendict = __import__("builtins").frozendict
        typ = frozendict[str, int]
        assert self.decode(b'{"a": 1, "b": 2}', typ) == frozendict(a=1, b=2)
        self.check_dup(b'{"a": 1, "\\u0061": 2}', typ)
        assert self.decode(b'{"0": 1, "-0": 2}', frozendict[int, int]) == {0: 2}

    # ---- Struct ----

    def test_struct_known_field(self):
        class S(msgspec.Struct):
            a: int
            b: int = 0

        assert self.decode(b'{"b": 2, "a": 1}', S) == S(1, 2)
        self.check_dup(b'{"a": 1, "b": 2, "a": 3}', S)
        self.check_dup(b'{"a": 1, "\\u0061": 3}', S)
        self.check_dup(b'{"a": 1, "a": null}', S)

    def test_struct_renamed_field(self):
        class S(msgspec.Struct, rename="camel"):
            field_one: int

        assert self.decode(b'{"fieldOne": 1, "field_one": 2}', S) == S(1)
        self.check_dup(b'{"fieldOne": 1, "fieldOne": 2}', S, key="fieldOne")

    def test_struct_gc_false_omit_defaults(self):
        assert self.decode(b"{}", DupGcOmit) == DupGcOmit()
        assert self.decode(b'{"fieldTwo": [1]}', DupGcOmit) == DupGcOmit(0, [1])
        self.check_dup(b'{"fieldOne": 1, "fieldOne": 2}', DupGcOmit, key="fieldOne")
        self.check_dup(
            b'{"fieldTwo": [], "fieldOne": 1, "fieldTwo": []}',
            DupGcOmit,
            key="fieldTwo",
        )

    def test_struct_ignored_keys(self):
        class S(msgspec.Struct):
            count: int

        assert self.decode(b'{"count": 1, "x": 1, "y": 2}', S) == S(1)
        self.check_dup(b'{"count": 1, "x": 1, "x": 2}', S, key="x")
        self.check_dup(b'{"x": 1, "count": 1, "\\u0078": 2}', S, key="x")
        self.check_dup(
            '{"count": 1, "\U0001f600": 1, "\\ud83d\\ude00": 2}'.encode(),
            S,
            key="\U0001f600",
        )

    def test_struct_ignored_nested_values_checked(self):
        class S(msgspec.Struct):
            count: int

        self.check_dup(b'{"count": 1, "x": {"a": 1, "a": 2}}', S, path="$['x']")
        self.check_dup(
            b'{"count": 1, "x": {"y": [0, {"z": {"a": 1, "a": 2}}]}}',
            S,
            path="$['x']['y'][1]['z']",
        )
        self.check_dup(
            b'{"count": 1, "x\\u00e9": [{"a": 1, "a": 2}]}', S, path="$['xé'][0]"
        )
        # Sibling skipped objects with the same keys are fine
        msg = b'{"count": 1, "x": [{"a": 1, "b": 2}, {"a": 1, "b": 2}], "y": {"a": {}}}'
        assert self.decode(msg, S) == S(1)

    def test_struct_nested(self):
        Inner, Outer = DupInner, DupOuter
        assert self.decode(
            b'{"inner": {"a": 1}, "items": [{"a": 1}, {"a": 2}]}', Outer
        ) == Outer(Inner(1), [Inner(1), Inner(2)])
        self.check_dup(b'{"inner": {"a": 1, "a": 2}}', Outer, path="$.inner")
        self.check_dup(
            b'{"inner": {"a": 1}, "items": [{"a": 1}, {"a": 1, "a": 2}]}',
            Outer,
            path="$.items[1]",
        )

    def test_struct_forbid_unknown_fields_takes_precedence(self):
        class S(msgspec.Struct, forbid_unknown_fields=True):
            a: int

        typ, text = self.error(b'{"a": 1, "x": 1, "x": 2}', S)
        assert text == "Object contains unknown field `x`"

    def test_struct_tag_field(self):
        class S(msgspec.Struct, tag=True):
            a: int

        assert self.decode(b'{"type": "S", "a": 1}', S) == S(1)
        self.check_dup(b'{"type": "S", "a": 1, "type": "S"}', S, key="type")
        self.check_dup(b'{"a": 1, "type": "S", "type": "S"}', S, key="type")
        self.check_dup(b'{"type": "S", "\\u0074ype": "S"}', S, key="type")
        # A conflicting later tag value is a duplicate first
        self.check_dup(b'{"type": "S", "type": "T"}', S, key="type")

    def test_struct_array_like_trailing_values_checked(self):
        class S(msgspec.Struct, array_like=True):
            a: int

        assert self.decode(b'[1, {"x": 1}]', S) == S(1)
        self.check_dup(b'[1, 2, {"x": 1, "x": 2}]', S, key="x", path="$[2]")
        self.check_dup(
            b'[1, [{"y": {"x": 1, "x": 2}}]]', S, key="x", path="$[1][0]['y']"
        )

    # ---- Struct unions (tag lookup may rewind and rescan) ----

    def test_struct_union(self):
        typ = Union[DupTagA, DupTagB]
        assert self.decode(b'{"type": "DupTagA", "x": 1}', typ) == DupTagA(1)
        assert self.decode(b'{"x": 1, "type": "DupTagA"}', typ) == DupTagA(1)
        assert self.decode(b'{"y": 1, "z": 2, "type": "DupTagB"}', typ) == DupTagB(1)
        # tag first
        self.check_dup(b'{"type": "DupTagA", "x": 1, "x": 2}', typ, key="x")
        self.check_dup(
            b'{"type": "DupTagA", "x": 1, "type": "DupTagA"}', typ, key="type"
        )
        self.check_dup(b'{"type": "DupTagA", "x": 1, "q": 1, "q": 2}', typ, key="q")
        # A conflicting later discriminator is a duplicate
        self.check_dup(b'{"type": "DupTagA", "type": "DupTagB"}', typ, key="type")
        # tag not first (rewind)
        self.check_dup(b'{"x": 1, "x": 2, "type": "DupTagA"}', typ, key="x")
        self.check_dup(b'{"x": 1, "type": "DupTagA", "x": 2}', typ, key="x")
        self.check_dup(
            b'{"x": 1, "type": "DupTagA", "type": "DupTagA"}', typ, key="type"
        )
        self.check_dup(b'{"q": 1, "q": 2, "x": 1, "type": "DupTagA"}', typ, key="q")
        self.check_dup(
            b'{"q": {"a": 1, "a": 2}, "x": 1, "type": "DupTagA"}',
            typ,
            path="$['q']",
        )

    def test_struct_union_scan_checks_before_tag_errors(self):
        """The scan for the tag checks names like the decoding pass, so a
        repeat before a missing or invalid tag is reported first"""
        typ = Union[DupTagA, DupTagB]
        self.check_dup(b'{"x": 1, "x": 2}', typ, key="x")
        self.check_dup(b'{"x": 1, "x": 2, "type": "Bad"}', typ, key="x")
        self.check_dup(b'{"q": {"a": 1, "a": 2}, "type": "Bad"}', typ, path="$['q']")
        self.check_dup(b'{"q": [{"a": 1, "a": 2}], "type": 1}', typ, path="$['q'][0]")
        # wrong-typed tag values are skipped with checking before the type error
        self.check_dup(b'{"type": {"a": 1, "a": 2}}', typ, path="$.type")
        # Without repeats, the tag errors are unchanged
        typ_, text = self.error(b'{"x": 1}', typ)
        assert text == "Object missing required field `type`"
        typ_, text = self.error(b'{"x": 1, "type": "Bad"}', typ)
        assert text == "Invalid value 'Bad' - at `$.type`"

    def test_struct_union_scan_precedence(self):
        """Documented exception: when the tag isn't first, the scan for it
        reports a repeated name before the tag ahead of a type error in an
        earlier member, which is only found by the decoding pass."""
        typ = Union[DupTagA, DupTagB]
        self.check_dup(b'{"x": "bad", "q": 1, "q": 2, "type": "DupTagA"}', typ, key="q")
        # With the tag first there is no scan, members are decoded in order
        typ_, text = self.error(b'{"type": "DupTagA", "x": "bad", "q": 1, "q": 2}', typ)
        assert text == "Expected `int`, got `str` - at `$.x`"

    def test_int_tag_union(self):
        typ = Union[DupIntTagA, DupIntTagB]
        assert self.decode(b'{"kind": 1, "x": 2}', typ) == DupIntTagA(2)
        assert self.decode(b'{"x": 2, "kind": 1}', typ) == DupIntTagA(2)
        self.check_dup(b'{"kind": 1, "kind": 1}', typ, key="kind")
        self.check_dup(b'{"kind": 1, "x": 1, "kind": 2}', typ, key="kind")
        self.check_dup(b'{"x": 1, "kind": 1, "kind": 2}', typ, key="kind")
        self.check_dup(b'{"kind": {"a": 1, "a": 2}}', typ, path="$.kind")

    def test_tagged_array_union_trailing_objects(self):
        typ = Union[DupArrA, DupArrB]
        assert self.decode(b'["DupArrA", 1, {"q": 1}]', typ) == DupArrA(1)
        self.check_dup(b'["DupArrA", 1, {"q": 1, "q": 2}]', typ, key="q", path="$[2]")
        self.check_dup(
            b'["DupArrB", 1, 2, [{"q": 1, "q": 2}]]', typ, key="q", path="$[3][0]"
        )

    # ---- TypedDict ----

    def test_typeddict(self):
        class TD(TypedDict, total=False):
            a: int
            b: int

        assert self.decode(b'{"a": 1, "b": 2, "c": 3}', TD) == {"a": 1, "b": 2}
        self.check_dup(b'{"a": 1, "a": 2}', TD)
        self.check_dup(b'{"a": 1, "\\u0061": 2}', TD)
        self.check_dup(b'{"a": 1, "c": 1, "c": 2}', TD, key="c")
        self.check_dup(b'{"a": 1, "c": {"d": 1, "d": 2}}', TD, key="d", path="$['c']")

    def test_typeddict_required(self):
        class TD(TypedDict):
            a: int
            b: int

        self.check_dup(b'{"a": 1, "a": 2, "b": 1}', TD)
        # The repeat is found before the missing required field
        self.check_dup(b'{"a": 1, "a": 2}', TD)

    # ---- dataclass / attrs ----

    def test_dataclass(self):
        @dataclass
        class DC:
            a: int
            b: int = 0

        assert self.decode(b'{"b": 2, "a": 1, "c": 3}', DC) == DC(1, 2)
        self.check_dup(b'{"a": 1, "a": 2}', DC)
        self.check_dup(b'{"b": 1, "a": 1, "b": 2}', DC, key="b")
        self.check_dup(b'{"a": 1, "\\u0061": 2}', DC)
        self.check_dup(b'{"a": 1, "c": 1, "c": 2}', DC, key="c")
        self.check_dup(
            b'{"a": 1, "c": [{"d": 1, "d": 2}]}', DC, key="d", path="$['c'][0]"
        )

    def test_dataclass_post_init_not_called(self):
        calls = []

        @dataclass
        class DC:
            a: int = 0

            def __post_init__(self):
                calls.append(self.a)

        with pytest.raises(msgspec.ValidationError):
            self.decode(b'{"a": 1, "a": 2}', DC)
        assert calls == []

    def test_dataclass_many_fields(self):
        fields = [f"f{i}" for i in range(300)]
        DC = dataclasses_make(fields)
        obj = {f: i for i, f in enumerate(fields)}
        msg = msgspec.json.encode(obj)
        assert self.decode(msg, DC) == DC(**obj)
        self.check_dup(msg[:-1] + b', "f299": 1}', DC, key="f299")
        self.check_dup(msg[:-1] + b', "f0": 1}', DC, key="f0")

    def test_attrs(self):
        A = dup_attrs_class()
        assert self.decode(b'{"b": 2, "a": 1}', A) == A(1, 2)
        self.check_dup(b'{"a": 1, "b": 2, "a": 3}', A)
        self.check_dup(b'{"a": 1, "x": 1, "x": 2}', A, key="x")
        self.check_dup(b'{"a": 1, "d": {"e": 1, "e": 2}}', A, key="e", path="$['d']")

    # ---- NamedTuple ----

    def test_namedtuple(self):
        assert self.decode(b'[1, {"x": 1}]', DupNT) == DupNT(1, {"x": 1})
        self.check_dup(b'[1, {"x": 1, "x": 2}]', DupNT, key="x", path="$[1]")
        # Object input is rejected with the usual type error
        typ, text = self.error(b'{"a": 1, "a": 2}', DupNT)
        assert text == "Expected `array`, got `object`"

    # ---- Raw and custom values ----

    def test_raw_values_checked(self):
        class S(msgspec.Struct):
            raw: msgspec.Raw

        assert bytes(self.decode(b'{"raw": {"a": 1}}', S).raw) == b'{"a": 1}'
        self.check_dup(b'{"raw": {"a": 1, "a": 2}}', S, path="$.raw")
        self.check_dup(
            b'{"raw": [{"a": {"b": 1, "b": 2}}]}', S, key="b", path="$.raw[0]['a']"
        )
        self.check_dup(b'{"a": 1, "a": 2}', msgspec.Raw)
        self.check_dup(
            b'{"x": {"a": 1, "a": 2}}', dict[str, msgspec.Raw], path="$[...]"
        )

    def test_dec_hook_custom_type(self):
        def dec_hook(typ, obj):
            return typ(obj)

        dec = msgspec.json.Decoder(
            DupValue, dec_hook=dec_hook, forbid_duplicate_keys=True
        )
        assert dec.decode(b'{"a": 1}').value == {"a": 1}
        with pytest.raises(msgspec.ValidationError) as rec:
            dec.decode(b'{"a": 1, "a": 2}')
        assert str(rec.value) == dup_message("a")

    def test_wrong_type_error_unchanged(self):
        with pytest.raises(
            msgspec.ValidationError, match="Expected `int`, got `object`"
        ):
            self.decode(b'{"a": 1}', int)

    # ---- error precedence ----

    def precedence_types(self):
        return [
            (dict[str, Union[int, dict]], "$[...]"),
            (DupPS, "$.a"),
            (DupPTD, "$.a"),
            (DupPDC, "$.a"),
            (dup_attrs_class(), "$.a"),
        ]

    def test_precedence_repeat_before_its_value(self):
        """A repeated name is refused before its ':' and value are read"""
        for typ, _ in self.precedence_types() + [(msgspec.Raw, None)]:
            for msg in [
                b'{"a": 1, "a": "wrong type"}',
                b'{"a": 1, "a" 2}',
                b'{"a": 1, "a": tru}',
                b'{"a": 1, "a": {"b": 1, "b": 2}}',
                b'{"a": 1, "a"',
            ]:
                self.check_dup(msg, typ, dec_hook=dup_dec_hook)

    def test_precedence_earlier_errors_win(self):
        """Errors from earlier members are reported before a later repeat"""
        for typ, path in self.precedence_types():
            typ_, text = self.error(
                b'{"a": "wrong", "a": 1}', typ, dec_hook=dup_dec_hook
            )
            assert typ_ is msgspec.ValidationError
            assert text.startswith("Expected `")
            assert text.endswith(f" - at `{path}`")
            # A repeat nested in an earlier member's value
            self.check_dup(
                b'{"b": {"c": 1, "c": 2}, "b": 1}',
                typ,
                key="c",
                path=path.replace(".a", ".b"),
                dec_hook=dup_dec_hook,
            )
            # Malformed JSON before the repeat
            typ_, text = self.error(b'{"a": 1, "b": {"x": 1,}, "a": 2}', typ)
            assert typ_ is msgspec.DecodeError
            assert "trailing comma" in text

    def test_precedence_callbacks(self):
        """dec_hook isn't called for a repeated member's value, or for anything
        after it"""
        types = [t for t, _ in self.precedence_types()[1:]] + [dict[str, DupValue]]
        for typ in types:
            calls = []

            def dec_hook(t, obj):
                calls.append(obj)
                return DupValue(obj)

            with pytest.raises(msgspec.ValidationError) as rec:
                self.decode(
                    b'{"c": "first", "c": "second", "b": 1}', typ, dec_hook=dec_hook
                )
            assert str(rec.value) == dup_message("c")
            assert calls == ["first"]

    def test_precedence_object_end_checks(self):
        class S(msgspec.Struct):
            required: int

        class TD(TypedDict):
            required: int

        for typ in [S, TD]:
            self.check_dup(b'{"x": 1, "x": 2}', typ, key="x")
        self.check_dup(
            b'{"a": 1, "a": 2}', Annotated[dict[str, int], msgspec.Meta(max_length=1)]
        )

    # ---- wide objects ----

    @pytest.mark.parametrize("nkeys", [16383, 16384, 16385, 40000])
    def test_wide_objects(self, nkeys):
        keys = ", ".join(f'"k{i}": {i}' for i in range(nkeys))
        head = f'{{"count": 1, {keys}'
        assert self.decode((head + "}").encode(), DupWide) == DupWide(1)
        for dup in [0, 100, nkeys // 2, nkeys - 2, nkeys - 1]:
            self.check_dup(f'{head}, "k{dup}": 1}}'.encode(), DupWide, key=f"k{dup}")
        # duplicates only amongst late keys, escaped spelling
        self.check_dup(f'{head}, "z": 1, "\\u007a": 2}}'.encode(), DupWide, key="z")
        # nested in a skipped value
        self.check_dup(
            f'{{"count": 1, "x": {{{keys}, "k{nkeys - 1}": 0}}}}'.encode(),
            DupWide,
            key=f"k{nkeys - 1}",
            path="$['x']",
        )

    @pytest.mark.parametrize("nkeys", [100, 16385, 40000])
    def test_wide_objects_report_first_repeat(self, nkeys):
        """Repeats are reported when read, whatever the object's width"""
        keys = ", ".join(f'"k{i}": {i}' for i in range(nkeys))
        head = f'{{"count": 1, {keys}'
        # the last name: past 16384 names
        rep = f"k{nkeys - 1}"
        # the first repeat in input order wins over a later one
        self.check_dup(
            f'{head}, "late": 1, "k{nkeys - 1}": 1, "late": 2}}'.encode(),
            DupWide,
            key=f"k{nkeys - 1}",
        )
        # ... over a later repeat in a child object
        self.check_dup(
            f'{head}, "{rep}": 1, "x": {{"a": 1, "a": 2}}}}'.encode(), DupWide, key=rep
        )
        # ... over a later type error
        self.check_dup(
            f'{head}, "{rep}": 1, "other": "bad"}}'.encode(), DupWide, key=rep
        )
        # ... and over a later syntax error
        self.check_dup(f'{head}, "{rep}": 1, "other": }}'.encode(), DupWide, key=rep)
        for typ in [Any, DupPTD, DupPDC, msgspec.Raw]:
            self.check_dup(
                f'{head}, "{rep}": 1, "a": "bad", "x": {{"a": 1, "a": 2}}}}'.encode(),
                typ,
                key=rep,
            )

    def test_untyped_huge_object(self):
        obj = {f"k{i}": i for i in range(20000)}
        msg = msgspec.json.encode(obj)
        assert self.decode(msg) == obj
        self.check_dup(msg[:-1] + b', "k19999": 1}', key="k19999")

    # ---- collision resistance ----

    @pytest.mark.parametrize("nkeys", [9, 100, 3000])
    @pytest.mark.parametrize("typ", [Any, DupWide, msgspec.Raw])
    def test_all_hashes_equal(self, constant_hash, typ, nkeys):
        """With every name hashing the same, tracking falls back to a balanced
        tree and still finds exactly the repeated names"""
        fallbacks = msgspec._core._testing_dupkeys_tree_fallbacks()
        # equal-size names with long common prefixes
        names = [f"{'p' * 40}{i:06d}" for i in range(nkeys)]
        body = ", ".join(f'"{k}": 0' for k in names)
        msg = f"{{{body}}}".encode()
        res = self.decode(msg, typ)
        if typ is Any:
            assert res == dict.fromkeys(names, 0)
        for i in sorted({0, 1, nkeys // 2, nkeys - 1}):
            self.check_dup(
                msg[:-1] + f', "{names[i]}": 1}}'.encode(), typ, key=names[i]
            )
        # A name that differs only in its last byte is not a repeat
        res = self.decode(msg[:-1] + f', "{"p" * 40}x": 1}}'.encode(), typ)
        if nkeys >= 100:
            assert msgspec._core._testing_dupkeys_tree_fallbacks() > fallbacks

    def test_all_hashes_equal_nested_and_reused(self, constant_hash):
        names = [f"n{i}" for i in range(500)]
        inner = "{" + ", ".join(f'"{k}": [{{"{k}": 1}}]' for k in names) + "}"
        msg = f'{{"count": 1, "x": {inner}, "y": {inner}}}'.encode()
        assert self.decode(msg, DupWide) == DupWide(1)
        dec = msgspec.json.Decoder(DupWide, forbid_duplicate_keys=True)
        bad = f'{{"count": 1, "x": {inner[:-1]}, "n250": 0}}}}'.encode()
        for _ in range(3):
            with pytest.raises(msgspec.ValidationError) as rec:
                dec.decode(bad)
            assert str(rec.value) == dup_message("n250", "$['x']")
            assert dec.decode(msg) == DupWide(1)

    def test_benign_wide_object_uses_hash_table(self):
        fallbacks = msgspec._core._testing_dupkeys_tree_fallbacks()
        obj = {f"key-{i}": i for i in range(200_000)}
        msg = msgspec.json.encode(obj)
        assert self.decode(msg) == obj
        assert self.decode(msg, DupWide) == DupWide()
        assert msgspec._core._testing_dupkeys_tree_fallbacks() == fallbacks

    # ---- storage ----

    @pytest.mark.parametrize(
        "capacity, required, itemsize, expected",
        [
            (0, 1, 16, 16),
            (16, 17, 16, 32),
            (16, 100, 16, 100),
            (0, 0, 1, 16),
        ],
    )
    def test_grow_capacity(self, capacity, required, itemsize, expected):
        grow = msgspec._core._testing_dupkeys_grow_capacity
        assert grow(capacity, required, itemsize) == expected

    def test_grow_capacity_checked(self):
        grow = msgspec._core._testing_dupkeys_grow_capacity
        max_size = sys.maxsize
        for itemsize in [1, 8, 16, 24]:
            max_items = max_size // itemsize
            # doubling past the limit is capped, never wrapped
            assert grow(max_items // 2 + 1, max_items // 2 + 2, itemsize) == max_items
            assert grow(max_items, max_items, itemsize) == max_items
            if itemsize > 1:
                with pytest.raises(MemoryError):
                    grow(max_items, max_items + 1, itemsize)
                with pytest.raises(MemoryError):
                    grow(0, max_size, itemsize)
            with pytest.raises(MemoryError):
                grow(0, -1, itemsize)

    def test_names_survive_buffer_mutation(self):
        """Names are copied when read, so a callback mutating a writable input
        buffer can't change a recorded name"""
        buf = bytearray(b'{"q": 1, "c": "x", "q": 2}')

        def dec_hook(typ, obj):
            buf[2] = ord("z")  # '"q"' -> '"z"' for the first member
            return DupValue(obj)

        for typ in [DupPS, DupPTD, DupPDC]:
            buf[2] = ord("q")
            with pytest.raises(msgspec.ValidationError) as rec:
                msgspec.json.Decoder(
                    typ, dec_hook=dec_hook, forbid_duplicate_keys=True
                ).decode(buf)
            assert str(rec.value) == dup_message("q")

    def test_decoder_reuse_after_error(self):
        dec = msgspec.json.Decoder(DupWide, forbid_duplicate_keys=True)
        wide = ", ".join(f'"\\u006b{i}": {i}' for i in range(1000))
        for _ in range(3):
            with pytest.raises(msgspec.ValidationError) as rec:
                dec.decode(f'{{{wide}, "x": {{"\\u0061": 1, "a": 2}}}}'.encode())
            assert str(rec.value) == dup_message("a", "$['x']")
            with pytest.raises(msgspec.ValidationError) as rec:
                dec.decode(f'{{{wide}, "k7": 1}}'.encode())
            assert str(rec.value) == dup_message("k7")
            assert dec.decode(f'{{{wide}, "count": 3}}'.encode()) == DupWide(3)
            assert dec.decode(b'{"a": 1, "b": {"a": 1}}') == DupWide()

    def test_no_leaks_on_errors(self):
        tracemalloc = pytest.importorskip("tracemalloc")
        wide = ", ".join(f'"k{i}": {{"x": {i}}}' for i in range(300))
        cases = [
            (Any, f'{{{wide}, "k3": 1}}'),
            (DupWide, f'{{{wide}, "k3": 1}}'),
            (DupPTD, f'{{{wide}, "k3": 1}}'),
            (DupPDC, f'{{"a": 1, {wide}, "a": 2}}'),
            (msgspec.Raw, f'{{"y": [{{{wide}, "k3": 1}}]}}'),
            (Union[DupTagA, DupTagB], f'{{{wide}, "k3": 1, "type": "DupTagA"}}'),
            (DupWide, f'{{{wide}, "k3" 1}}'),
        ]
        decoders = [
            (msgspec.json.Decoder(t, forbid_duplicate_keys=True), m.encode())
            for t, m in cases
        ]

        def run():
            for dec, msg in decoders:
                with pytest.raises(msgspec.DecodeError):
                    dec.decode(msg)

        run()
        gc.collect()
        tracemalloc.start()
        try:
            run()
            gc.collect()
            before = tracemalloc.get_traced_memory()[0]
            for _ in range(20):
                run()
            gc.collect()
            after = tracemalloc.get_traced_memory()[0]
        finally:
            tracemalloc.stop()
        assert after - before < 20_000

    @pytest.mark.parametrize("constant", [False, True])
    def test_allocation_failures(self, constant):
        """Every allocation made while decoding with tracking can fail cleanly"""
        _testcapi = pytest.importorskip("_testcapi")
        if not hasattr(_testcapi, "set_nomemory"):
            pytest.skip("requires _testcapi.set_nomemory")
        set_hash = msgspec._core._testing_dupkeys_constant_hash
        # enough names to grow the table (and with `constant`, use the tree)
        wide = ", ".join(f'"\\u006b{i}": [{{"x": {i}}}]' for i in range(150))
        ok_msg = f'{{"count": 1, {wide}, "y": {{"a": 1}}}}'.encode()
        bad_msg = f'{{"count": 1, {wide}, "k149": 0}}'.encode()
        dec = msgspec.json.Decoder(DupWide, forbid_duplicate_keys=True)
        previous = set_hash(constant)
        fallbacks = msgspec._core._testing_dupkeys_tree_fallbacks()
        try:
            for msg, expected in [(ok_msg, DupWide(1)), (bad_msg, None)]:
                memory_errors = 0
                for start in range(1, 2000):
                    _testcapi.set_nomemory(start, start + 1)
                    try:
                        res = dec.decode(msg)
                        failed = None
                    except MemoryError:
                        failed = "memory"
                    except msgspec.ValidationError as exc:
                        failed = str(exc)
                    finally:
                        _testcapi.remove_mem_hooks()
                    if failed == "memory":
                        memory_errors += 1
                        continue
                    if expected is None:
                        assert failed == dup_message("k149")
                    else:
                        assert failed is None and res == expected
                    if start > 50:
                        break
                assert memory_errors > 5
            used_tree = msgspec._core._testing_dupkeys_tree_fallbacks() > fallbacks
            assert used_tree == constant
        finally:
            set_hash(previous)

    # ---- paths for arbitrary member names ----

    @pytest.mark.parametrize(
        "name_json, shown",
        [
            (b'"a.b"', "['a.b']"),
            (b'"a"', "['a']"),
            (b'""', "['']"),
            (b'"\\n"', "['\\n']"),
            (b'"it\'s"', '["it\'s"]'),
            (b'"a\\"b"', "['a\"b']"),
            (b'"[0]"', "['[0]']"),
            (b'"\\u00e9"', "['é']"),
            (b'"`"', "['`']"),
        ],
    )
    def test_member_name_paths(self, name_json, shown):
        msg = b'{"count": 1, ' + name_json + b': {"z": 1, "z": 2}}'
        self.check_dup(msg, DupWide, key="z", path="$" + shown)

    def test_member_name_paths_unambiguous(self):
        a = self.error(b'{"a.b": {"z": 1, "z": 2}}', DupWide)
        b = self.error(b'{"a": {"b": {"z": 1, "z": 2}}}', DupWide)
        assert a[1] == dup_message("z", "$['a.b']")
        assert b[1] == dup_message("z", "$['a']['b']")

    # ---- invalid keys behave as before ----

    @pytest.mark.parametrize(
        "key, err",
        [
            (b'"\\ud800"', "unexpected end of hex escape"),
            (b'"\\udc00"', "invalid utf-16 surrogate pair"),
            (b'"\\ud800\\u0041"', "invalid utf-16 surrogate pair"),
            (b'"\\q"', "invalid escaped character"),
        ],
    )
    def test_skipped_invalid_keys_error_unchanged(self, key, err):
        msg = b'{"count": 1, "x": {' + key + b": 1}}"
        with pytest.raises(msgspec.DecodeError, match=err):
            msgspec.json.decode(msg, type=DupWide)
        with pytest.raises(msgspec.DecodeError, match=err):
            self.decode(msg, DupWide)

    # ---- invalid UTF-8 ----

    @pytest.mark.parametrize("forbid", [False, True])
    @pytest.mark.parametrize("name", [b"k\xff", b"k\\n\xff"])
    @pytest.mark.parametrize(
        "template",
        [
            b'{"%s": 1}',
            b'{"count": 1, "%s": 1}',
            b'{"%s": {"z": 1}, "count": 1}',
            b'{"x": {"%s": 1}, "count": 1}',
            b'{"x": [{"%s": 1}], "count": 1}',
            b'{"count": 1, "x": "%s"}',
        ],
    )
    def test_invalid_utf8_refused(self, forbid, name, template):
        msg = template % name
        for type in [Any, msgspec.Raw, DupWide, DupWideTD, DupWideDC, DupTagged]:
            with pytest.raises(msgspec.DecodeError) as rec:
                msgspec.json.decode(msg, type=type, forbid_duplicate_keys=forbid)
            assert str(rec.value) == "Invalid UTF-8 encoded string"

    @pytest.mark.parametrize(
        "type", [Any, msgspec.Raw, DupWide, DupWideTD, DupWideDC, DupTagged]
    )
    def test_invalid_utf8_and_duplicate_first_error_wins(self, type):
        def check_utf8(msg):
            with pytest.raises(msgspec.DecodeError) as rec:
                self.decode(msg, type)
            assert str(rec.value) == "Invalid UTF-8 encoded string"

        # A repeated name that isn't valid UTF-8 is refused the first time
        check_utf8(b'{"\xff": 1, "\xff": 2}')
        check_utf8(b'{"x": {"\xff": 1, "\xff": 2}}')
        # Invalid UTF-8 first, then a repeated name
        check_utf8(b'{"\xff": 1, "a": 1, "a": 2}')
        check_utf8(b'{"a": "\xff", "a": 2}')
        check_utf8(b'{"x": {"a": "\xff", "a": 2}}')
        # A repeated name first, then invalid UTF-8 (in its value, or later)
        self.check_dup(b'{"a": 1, "a": "\xff"}', type)
        self.check_dup(b'{"a": 1, "a": 2, "\xff": 3}', type)

    def test_invalid_utf8_then_duplicate_in_required_raw(self):
        class TD(TypedDict):
            r: msgspec.Raw

        msg = b'{"r": {"a": 1, "a": 2}}'
        assert msgspec.json.decode(msg, type=TD) == {"r": msgspec.Raw(msg[6:-1])}
        self.check_dup(msg, TD, path="$.r")
        with pytest.raises(msgspec.DecodeError, match="Invalid UTF-8"):
            self.decode(b'{"r": {"\xff": 1, "a": 1, "a": 2}}', TD)


def dataclasses_make(fields):
    import dataclasses

    return dataclasses.make_dataclass("DC", [(f, int) for f in fields])
