import dataclasses
import datetime
import enum
import sys
import uuid
from decimal import Decimal

import pytest

import msgspec

try:
    import yaml  # noqa
except ImportError:
    pytestmark = pytest.mark.skip(reason="PyYAML is not installed")

from .utils import py315_or_later_only

if sys.version_info >= (3, 15):
    # This is needed for `ruff` to recognize `frozendict` name
    # and to not raise `F821`:
    from builtins import frozendict

UTC = datetime.timezone.utc


class ExStruct(msgspec.Struct):
    x: int
    y: str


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
    assert set(dir(msgspec.yaml)) == {"encode", "decode"}


def test_pyyaml_not_installed_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)

    with pytest.raises(ImportError, match="PyYAML"):
        msgspec.yaml.encode(1)

    with pytest.raises(ImportError, match="PyYAML"):
        msgspec.yaml.decode("1", type=int)


@pytest.mark.parametrize(
    "val",
    [
        None,
        True,
        False,
        1,
        1.5,
        "fizz",
        datetime.datetime(2022, 1, 2, 3, 4, 5, 6),
        datetime.datetime(2022, 1, 2, 3, 4, 5, 6, UTC),
        datetime.date(2022, 1, 2),
        [1, 2],
        {"one": 2},
        {1: "two"},
    ],
)
def test_roundtrip_any(val):
    msg = msgspec.yaml.encode(val)
    res = msgspec.yaml.decode(msg)
    assert res == val


@pytest.mark.parametrize(
    "val, type",
    [
        (None, None),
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
        (ExStruct(1, "two"), ExStruct),
        (ExDataclass(1, "two"), ExDataclass),
    ],
)
def test_roundtrip_typed(val, type):
    msg = msgspec.yaml.encode(val)
    res = msgspec.yaml.decode(msg, type=type)
    assert res == val


@py315_or_later_only
def test_roundtrip_frozendict():
    val = frozendict({"x": 1})
    msg = msgspec.yaml.encode(val)
    res = msgspec.yaml.decode(msg, type=frozendict[str, int])
    assert res == val
    assert type(res) is frozendict


def test_encode_error():
    class Oops:
        pass

    with pytest.raises(TypeError, match="Encoding objects of type Oops is unsupported"):
        msgspec.yaml.encode(Oops())


def test_encode_enc_hook():
    msg = msgspec.yaml.encode(Decimal(1.5), enc_hook=str)
    assert msgspec.yaml.decode(msg) == "1.5"


@pytest.mark.parametrize("order", [None, "deterministic"])
def test_encode_order(order):
    msg = {"y": 1, "x": 2, "z": 3}
    res = msgspec.yaml.encode(msg, order=order)
    sol = yaml.safe_dump(msg, sort_keys=bool(order)).encode("utf-8")
    assert res == sol


def test_decode_str_or_bytes_like():
    assert msgspec.yaml.decode("[1, 2]") == [1, 2]
    assert msgspec.yaml.decode(b"[1, 2]") == [1, 2]
    assert msgspec.yaml.decode(bytearray(b"[1, 2]")) == [1, 2]
    assert msgspec.yaml.decode(memoryview(b"[1, 2]")) == [1, 2]
    with pytest.raises(TypeError):
        msgspec.yaml.decode(1)


@pytest.mark.parametrize(
    "msg",
    [
        b"{{",
        b"!!binary 123",
        b"date: 2025-02-29",
        b"timestamp: 2024-01-01T24:00:00Z",
        b"number: !!int invalid",
        b"flag: !!bool maybe",
        b"number: !!int ''",
        b"timestamp: !!timestamp abc",
    ],
)
def test_decode_parse_error(msg):
    with pytest.raises(msgspec.DecodeError):
        msgspec.yaml.decode(msg)


def test_decode_validation_error():
    with pytest.raises(msgspec.ValidationError, match="Expected `str`"):
        msgspec.yaml.decode(b"[1, 2, 3]", type=list[str])


@pytest.mark.parametrize("strict", [True, False])
def test_decode_strict_or_lax(strict):
    msg = b"a: ['1', '2']"
    typ = dict[str, list[int]]

    if strict:
        with pytest.raises(msgspec.ValidationError, match="Expected `int`"):
            msgspec.yaml.decode(msg, type=typ, strict=strict)
    else:
        res = msgspec.yaml.decode(msg, type=typ, strict=strict)
        assert res == {"a": [1, 2]}


def test_decode_dec_hook():
    def dec_hook(typ, val):
        if typ is Decimal:
            return Decimal(val)
        raise TypeError

    res = msgspec.yaml.decode("'1.5'", type=Decimal, dec_hook=dec_hook)
    assert res == Decimal("1.5")


@pytest.mark.parametrize(
    "val",
    [
        {(1, 2): "a"},
        {((1, 2), (3,)): "a"},
        {(1, "two", None): "a"},
        {(): "a"},
        {"outer": {(1, 2): ["nested"]}},
        [{(1, 2): "a"}, {(3, 4): "b"}],
    ],
)
def test_roundtrip_tuple_keys(val):
    msg = msgspec.yaml.encode(val)
    assert msgspec.yaml.decode(msg) == val


def test_decode_tuple_key_typed():
    msg = msgspec.yaml.encode({(1, 2): "a"})
    assert msgspec.yaml.decode(msg, type=dict[tuple[int, int], str]) == {(1, 2): "a"}


def test_decode_frozenset_key_typed():
    msg = msgspec.yaml.encode({frozenset({1, 2}): "a"})
    res = msgspec.yaml.decode(msg, type=dict[frozenset[int], str])
    assert res == {frozenset({1, 2}): "a"}


def test_decode_set_key():
    # An explicitly tagged set used as a key is loaded as a frozenset
    assert msgspec.yaml.decode("? !!set {1: null, 2: null}\n: a\n") == {
        frozenset({1, 2}): "a"
    }


def test_decode_array_like_struct_key_typed():
    class Point(msgspec.Struct, frozen=True, array_like=True):
        x: int
        y: int

    msg = msgspec.yaml.encode({Point(1, 2): "a"})
    assert msgspec.yaml.decode(msg, type=dict[Point, str]) == {Point(1, 2): "a"}


def test_decode_mapping_key_still_errors():
    with pytest.raises(msgspec.DecodeError, match="unhashable key"):
        msgspec.yaml.decode("? {a: 1}\n: v\n")


def test_decode_recursive_value():
    res = msgspec.yaml.decode("a: &x [*x]\n")
    assert isinstance(res["a"], list)
    assert res["a"][0] is res["a"]


def test_decode_aliased_sequence_key_bomb_errors():
    lines = ["? - &a0 [1, 2]"]
    for i in range(1, 25):
        lines.append(f"  - &a{i} [*a{i - 1}, *a{i - 1}]")
    lines.append(": boom")
    payload = "\n".join(lines) + "\n"
    with pytest.raises(msgspec.DecodeError, match="unhashable key"):
        msgspec.yaml.decode(payload)
