import dataclasses
import datetime
import enum
import sys
import uuid
from decimal import Decimal

import pytest

import msgspec

try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None

try:
    import tomli_w
except ImportError:
    tomli_w = None

from .utils import py315_or_later_only

if sys.version_info >= (3, 15):
    # This is needed for `ruff` to recognize `frozendict` name
    # and to not raise `F821`:
    from builtins import frozendict

needs_decode = pytest.mark.skipif(
    tomllib is None, reason="Neither tomllib or tomli are installed"
)
needs_encode = pytest.mark.skipif(tomli_w is None, reason="tomli_w is not installed")

PY311 = sys.version_info[:2] >= (3, 11)

UTC = datetime.timezone.utc


class ExStruct(msgspec.Struct):
    x: int
    y: str


class ExIntKeysStruct(msgspec.Struct, int_keys={"a": 1, "b": 2}):
    a: int
    b: str


class ExArrayStruct(msgspec.Struct, array_like=True):
    x: int


@dataclasses.dataclass
class ExDataclass:
    x: int
    y: str


class ExEnum(enum.Enum):
    one = "one"
    two = "two"


class ExIntEnum(enum.IntEnum):
    one = 1
    two = 2


def test_module_dir():
    assert set(dir(msgspec.toml)) == {"encode", "decode"}


@pytest.mark.skipif(PY311, reason="tomllib is builtin in 3.11+")
def test_tomli_not_installed_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "tomli", None)

    with pytest.raises(ImportError, match="conda install"):
        msgspec.toml.decode("a = 1", type=int)


def test_tomli_w_not_installed_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "tomli_w", None)

    with pytest.raises(ImportError, match="conda install"):
        msgspec.toml.encode({"a": 1})


@pytest.mark.parametrize(
    "val",
    [
        True,
        False,
        1,
        1.5,
        "fizz",
        datetime.datetime(2022, 1, 2, 3, 4, 5, 6),
        datetime.datetime(2022, 1, 2, 3, 4, 5, 6, UTC),
        datetime.date(2022, 1, 2),
        datetime.time(12, 34),
        [1, 2],
        {"one": 2},
    ],
)
@needs_encode
@needs_decode
def test_roundtrip_any(val):
    msg = msgspec.toml.encode({"x": val})
    res = msgspec.toml.decode(msg)["x"]
    assert res == val


@pytest.mark.parametrize(
    "val, type",
    [
        (True, bool),
        (False, bool),
        (1, int),
        (1.5, float),
        ("fizz", str),
        (b"fizz", bytes),
        (b"fizz", bytearray),
        (datetime.datetime(2022, 1, 2, 3, 4, 5, 6), datetime.datetime),
        (datetime.datetime(2022, 1, 2, 3, 4, 5, 6, UTC), datetime.datetime),
        (datetime.date(2022, 1, 2), datetime.date),
        (datetime.time(12, 34), datetime.time),
        (uuid.uuid4(), uuid.UUID),
        (ExEnum.one, ExEnum),
        (ExIntEnum.one, ExIntEnum),
        ([1, 2], list[int]),
        ((1, 2), tuple[int, ...]),
        ({1, 2}, set[int]),
        (frozenset({1, 2}), frozenset[int]),
        (("one", 2), tuple[str, int]),
        ({"one": 2}, dict[str, int]),
        ({1: "two"}, dict[int, str]),
        ({datetime.date(2022, 1, 2): 1}, dict[datetime.date, int]),
        (
            {datetime.datetime(2022, 1, 2, 3, 4, 5, 6, UTC): 1},
            dict[datetime.datetime, int],
        ),
        ({datetime.time(12, 34): 1}, dict[datetime.time, int]),
        (ExStruct(1, "two"), ExStruct),
        (ExIntKeysStruct(1, "two"), ExIntKeysStruct),
        (ExDataclass(1, "two"), ExDataclass),
    ],
)
@needs_encode
@needs_decode
def test_roundtrip_typed(val, type):
    msg = msgspec.toml.encode({"x": val})
    res = msgspec.toml.decode(msg, type=dict[str, type])["x"]
    assert res == val


@needs_encode
@needs_decode
def test_roundtrip_struct_int_keys():
    """`int_keys` structs are written with decimal-string keys (TOML keys must be strings)
    and decoded back through the same keys."""
    val = ExIntKeysStruct(1, "two")
    msg = msgspec.toml.encode(val)
    assert msgspec.toml.decode(msg) == {"1": 1, "2": "two"}
    assert msgspec.toml.decode(msg, type=ExIntKeysStruct) == val


@py315_or_later_only
@needs_encode
@needs_decode
def test_roundtrip_frozendict():
    val = frozendict({"x": 1})
    msg = msgspec.toml.encode(val)
    res = msgspec.toml.decode(msg, type=frozendict[str, int])
    assert res == val
    assert type(res) is frozendict


@needs_encode
def test_encode_output_type():
    msg = msgspec.toml.encode({"x": 1})
    assert isinstance(msg, bytes)


@needs_encode
def test_encode_error():
    class Oops:
        pass

    with pytest.raises(TypeError, match="Encoding objects of type Oops is unsupported"):
        msgspec.toml.encode({"x": Oops()})


@needs_encode
@pytest.mark.parametrize("val", [[1, 2], 1, "x", None, ExArrayStruct(1)])
def test_encode_non_table_error(val):
    with pytest.raises(
        TypeError, match="TOML documents must be tables, got an object of type"
    ):
        msgspec.toml.encode(val)


@needs_encode
@pytest.mark.parametrize(
    "val",
    [{"x": 1, "y": "a"}, ExStruct(1, "a"), ExDataclass(1, "a")],
)
def test_encode_table_output(val):
    assert msgspec.toml.encode(val) == b'x = 1\ny = "a"\n'


@needs_encode
@needs_decode
def test_encode_enc_hook():
    msg = msgspec.toml.encode({"x": Decimal(1.5)}, enc_hook=str)
    assert msgspec.toml.decode(msg) == {"x": "1.5"}


@needs_encode
@pytest.mark.parametrize("order", [None, "deterministic"])
def test_encode_order(order):
    msg = {"y": 1, "x": ({"n": 1, "m": 2},), "z": [{"b": 1, "a": 2}]}
    res = msgspec.toml.encode(msg, order=order)
    if order:
        sol_msg = {"x": ({"m": 2, "n": 1},), "y": 1, "z": [{"a": 2, "b": 1}]}
    else:
        sol_msg = msg
    sol = tomli_w.dumps(sol_msg).encode("utf-8")
    assert res == sol


@needs_decode
def test_decode_str_or_bytes_like():
    assert msgspec.toml.decode("a = 1") == {"a": 1}
    assert msgspec.toml.decode(b"a = 1") == {"a": 1}
    assert msgspec.toml.decode(bytearray(b"a = 1")) == {"a": 1}
    assert msgspec.toml.decode(memoryview(b"a = 1")) == {"a": 1}
    with pytest.raises(TypeError):
        msgspec.toml.decode(1)


@needs_decode
@pytest.mark.parametrize("msg", [b"{{", b"!!binary 123"])
def test_decode_parse_error(msg):
    with pytest.raises(msgspec.DecodeError):
        msgspec.toml.decode(msg)


@needs_decode
@pytest.mark.parametrize("buffer_type", [bytes, bytearray, memoryview])
def test_decode_invalid_utf8(buffer_type):
    with pytest.raises(msgspec.DecodeError, match="utf-8"):
        msgspec.toml.decode(buffer_type(b"name = '\xff'"))
    assert msgspec.toml.decode(buffer_type(b"name = 'caf\xc3\xa9'")) == {
        "name": "caf\u00e9"
    }


@needs_decode
@pytest.mark.skipif(
    not hasattr(sys, "set_int_max_str_digits"),
    reason="sys.set_int_max_str_digits is not available",
)
def test_decode_integer_over_digit_limit():
    original_limit = sys.get_int_max_str_digits()
    limit = sys.int_info.str_digits_check_threshold
    sys.set_int_max_str_digits(limit)
    try:
        digits = "1" + "0" * (limit - 1)
        assert msgspec.toml.decode(f"value = {digits}") == {"value": 10 ** (limit - 1)}
        with pytest.raises(msgspec.DecodeError):
            msgspec.toml.decode(f"value = {digits}0")
    finally:
        sys.set_int_max_str_digits(original_limit)


@needs_decode
def test_decode_validation_error():
    with pytest.raises(msgspec.ValidationError, match="Expected `str`"):
        msgspec.toml.decode(b"a = [1, 2, 3]", type=dict[str, list[str]])


@needs_decode
@pytest.mark.parametrize("strict", [True, False])
def test_decode_strict_or_lax(strict):
    msg = b"a = ['1', '2']"
    typ = dict[str, list[int]]

    if strict:
        with pytest.raises(msgspec.ValidationError, match="Expected `int`"):
            msgspec.toml.decode(msg, type=typ, strict=strict)
    else:
        res = msgspec.toml.decode(msg, type=typ, strict=strict)
        assert res == {"a": [1, 2]}


@needs_decode
def test_decode_dec_hook():
    def dec_hook(typ, val):
        if typ is Decimal:
            return Decimal(val)
        raise TypeError

    res = msgspec.toml.decode("a = '1.5'", type=dict[str, Decimal], dec_hook=dec_hook)
    assert res == {"a": Decimal("1.5")}
