import datetime
import decimal
import enum
import json
import math
import re
import subprocess
import sys
import textwrap
import typing
import uuid
from base64 import b64encode
from collections import namedtuple
from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    Dict,
    FrozenSet,
    Generic,
    List,
    Literal,
    NamedTuple,
    NewType,
    Optional,
    Set,
    Tuple,
    TypedDict,
    TypeVar,
    Union,
)

import pytest

import msgspec
from msgspec import Meta

from .utils import (
    THREE_KINDS,
    WRAP_KINDS,
    layered_type,
    py315_or_later_only,
    temp_module,
    three_metas,
    wrapped_type,
)

if sys.version_info >= (3, 15):
    # This is needed for `ruff` to recognize `frozendict` name
    # and to not raise `F821`:
    from builtins import frozendict


PY311 = sys.version_info[:2] >= (3, 11)

T = TypeVar("T")


def test_any():
    assert msgspec.json.schema(Any) == {}


def test_raw():
    assert msgspec.json.schema(msgspec.Raw) == {}


def test_msgpack_ext():
    with pytest.raises(TypeError):
        assert msgspec.json.schema(msgspec.msgpack.Ext)


def test_custom():
    with pytest.raises(TypeError, match="Generating JSON schema for custom types"):
        assert msgspec.json.schema(complex)

    schema = {"type": "string", "format": "complex"}

    assert (
        msgspec.json.schema(Annotated[complex, Meta(extra_json_schema=schema)])
        == schema
    )


def test_custom_schema_hook():
    schema = {"type": "string", "format": "complex"}

    def schema_hook(cls):
        if cls is complex:
            return schema
        raise NotImplementedError

    assert msgspec.json.schema(complex, schema_hook=schema_hook) == schema
    assert msgspec.json.schema(
        Annotated[complex, Meta(extra_json_schema={"title": "A complex field"})],
        schema_hook=schema_hook,
    ) == {**schema, "title": "A complex field"}

    with pytest.raises(TypeError, match="Generating JSON schema for custom types"):
        msgspec.json.schema(slice, schema_hook=schema_hook)


def test_custom_schema_hook_empty_schema():
    assert msgspec.json.schema(list[complex], schema_hook=lambda cls: {}) == {
        "type": "array",
        "items": {},
    }


def test_custom_schema_hook_empty_cache():
    class SchemaCache(dict):
        def __call__(self, cls):
            return self.setdefault(cls, {"type": "string", "format": cls.__name__})

    cache = SchemaCache()
    assert msgspec.json.schema(complex, schema_hook=cache) == {
        "type": "string",
        "format": "complex",
    }


@pytest.mark.parametrize("kind", ["struct", "dataclass", "namedtuple"])
def test_custom_schema_hook_shared_defaults(kind):
    class CustomUUID(uuid.UUID):
        pass

    first = CustomUUID(int=1)
    second = CustomUUID(int=2)
    if kind == "struct":

        class Example(msgspec.Struct):
            a: CustomUUID = first
            b: CustomUUID = second

    elif kind == "dataclass":

        @dataclass
        class Example:
            a: CustomUUID = first
            b: CustomUUID = second

    else:

        class Example(NamedTuple):
            a: CustomUUID = first
            b: CustomUUID = second

    shared = {"type": "string", "format": "uuid"}

    def schema_hook(cls):
        assert cls is CustomUUID
        return shared

    result = msgspec.json.schema(Example, schema_hook=schema_hook)
    component = result["$defs"]["Example"]
    fields = (
        component["prefixItems"]
        if kind == "namedtuple"
        else list(component["properties"].values())
    )
    assert fields == [
        {"type": "string", "format": "uuid", "default": str(first)},
        {"type": "string", "format": "uuid", "default": str(second)},
    ]
    assert shared == {"type": "string", "format": "uuid"}
    assert msgspec.json.schema(CustomUUID, schema_hook=schema_hook) == shared


def test_custom_defaults_enc_hook():
    @dataclass
    class Palette:
        stops: tuple[complex, ...] = (1 + 2j,)

    class Style(msgspec.Struct):
        offset: complex = 3 + 4j
        palette: Palette = msgspec.field(default_factory=Palette)

    def schema_hook(cls):
        assert cls is complex
        return {"type": "string"}

    def enc_hook(value):
        assert isinstance(value, complex)
        return str(value)

    schema = msgspec.json.schema(Style, schema_hook=schema_hook, enc_hook=enc_hook)
    _, components = msgspec.json.schema_components(
        [Style], schema_hook=schema_hook, enc_hook=enc_hook
    )

    assert schema["$defs"] == components
    assert components["Style"]["properties"]["offset"]["default"] == "(3+4j)"
    assert components["Palette"]["properties"]["stops"]["default"] == ("(1+2j)",)
    assert "default" not in components["Style"]["properties"]["palette"]


@pytest.mark.parametrize("kind", ["struct", "dataclass", "namedtuple"])
def test_nonfinite_defaults_from_enc_hook(kind):
    class Struct(msgspec.Struct):
        value: complex = 1j

    @dataclass
    class Dataclass:
        value: complex = 1j

    class NamedTuple(typing.NamedTuple):
        value: complex = 1j

    source = {"values": [float("nan"), float("inf"), -float("inf"), 1.5]}

    def enc_hook(value):
        assert value == 1j
        return source

    cls = {"struct": Struct, "dataclass": Dataclass, "namedtuple": NamedTuple}[kind]
    schema = msgspec.json.schema(
        cls, schema_hook=lambda _: {"type": "object"}, enc_hook=enc_hook
    )
    component = schema["$defs"][cls.__name__]
    field = (
        component["prefixItems"][0]
        if kind == "namedtuple"
        else component["properties"]["value"]
    )
    assert field["default"] == {"values": [None, None, None, 1.5]}
    assert math.isnan(source["values"][0])
    assert source["values"][1:] == [float("inf"), -float("inf"), 1.5]
    assert msgspec.json.decode(msgspec.json.encode(schema)) == schema


@pytest.mark.parametrize("kind", ["struct", "dataclass", "namedtuple"])
@pytest.mark.parametrize("through_hook", [False, True])
def test_schema_nonfinite_set_defaults(kind, through_hook):
    values = frozenset({float("inf"), -float("inf"), 1.5})
    source = {"z": values, "a": frozenset({9, 2})}
    default = 1j if through_hook else values
    calls = []

    def enc_hook(value):
        calls.append(value)
        assert value == 1j
        return source

    if kind == "struct":

        class Example(msgspec.Struct):
            value: Any = default

    elif kind == "dataclass":

        @dataclass
        class Example:
            value: Any = default

    else:
        Example = namedtuple("Example", ["value"], defaults=[default])

    schema = msgspec.json.schema(Example, enc_hook=enc_hook)
    component = schema["$defs"]["Example"]
    field = (
        component["prefixItems"][0]
        if kind == "namedtuple"
        else component["properties"]["value"]
    )
    converted = field["default"]
    if through_hook:
        assert list(converted) == ["z", "a"]
        assert converted["a"] == [2, 9]
        converted = converted["z"]
    assert len(converted) == 3
    assert converted.count(None) == 2
    assert 1.5 in converted
    assert values == frozenset({float("inf"), -float("inf"), 1.5})
    assert source == {"z": values, "a": frozenset({9, 2})}
    assert calls == ([1j] if through_hook else [])
    json.dumps(schema, allow_nan=False)


@pytest.mark.parametrize("kind", ["struct", "dataclass", "namedtuple"])
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "scalar_type, value",
    [
        (int, 2),
        (str, "b"),
        (float, 1.5),
        (float, float("inf")),
        (float, -float("inf")),
        (float, float("nan")),
    ],
)
def test_schema_enum_scalar_subclass_defaults(kind, nested, scalar_type, value):
    class Value(scalar_type):
        pass

    item = Value(value)
    expected_item = None if scalar_type is float and not math.isfinite(value) else value
    source = [item, {"item": item, "nonfinite": float("nan")}] if nested else item
    expected = (
        [expected_item, {"item": expected_item, "nonfinite": None}]
        if nested
        else expected_item
    )
    E = enum.Enum("E", {"A": 0, "B": source})
    if kind == "struct":

        class Example(msgspec.Struct):
            value: Any = E.B

    elif kind == "dataclass":

        @dataclass
        class Example:
            value: Any = E.B

    else:
        Example = namedtuple("Example", ["value"], defaults=[E.B])

    schema = msgspec.json.schema(Example)
    component = schema["$defs"]["Example"]
    field = (
        component["prefixItems"][0]
        if kind == "namedtuple"
        else component["properties"]["value"]
    )
    assert field["default"] == expected
    assert json.loads(json.dumps(schema, allow_nan=False)) == schema
    assert E.B.value is source
    if nested:
        assert field["default"] is not source
        assert source[0] is source[1]["item"] is item
        assert math.isnan(source[1]["nonfinite"])
    assert msgspec.to_builtins(E.B) is source
    with pytest.raises(TypeError, match="unsupported"):
        msgspec.to_builtins(item)

    calls = []

    class Direct(msgspec.Struct):
        enum_value: Any = E.B
        direct_value: Any = item

    def enc_hook(obj):
        calls.append(obj)
        assert obj is item
        return "hooked"

    direct = msgspec.json.schema(Direct, enc_hook=enc_hook)
    props = direct["$defs"]["Direct"]["properties"]
    assert props["enum_value"]["default"] == expected
    assert props["direct_value"]["default"] == "hooked"
    assert len(calls) == 1 and calls[0] is item


def test_none():
    assert msgspec.json.schema(None) == {"type": "null"}


def test_bool():
    assert msgspec.json.schema(bool) == {"type": "boolean"}


def test_int():
    assert msgspec.json.schema(int) == {"type": "integer"}


def test_float():
    assert msgspec.json.schema(float) == {"type": "number"}


def test_string():
    assert msgspec.json.schema(str) == {"type": "string"}


@pytest.mark.parametrize("typ", [bytes, bytearray, memoryview])
def test_binary(typ):
    assert msgspec.json.schema(typ) == {
        "type": "string",
        "contentEncoding": "base64",
    }


@pytest.mark.parametrize(
    "annot, extra",
    [
        (None, {}),
        (Meta(tz=None), {}),
        (Meta(tz=True), {"format": "date-time"}),
        (Meta(tz=False), {}),
    ],
)
def test_datetime(annot, extra):
    typ = datetime.datetime
    if annot is not None:
        typ = Annotated[typ, annot]
    assert msgspec.json.schema(typ) == {"type": "string", **extra}


@pytest.mark.parametrize(
    "annot, extra",
    [
        (None, {}),
        (Meta(tz=None), {}),
        (Meta(tz=True), {"format": "time"}),
        (Meta(tz=False), {"format": "partial-time"}),
    ],
)
def test_time(annot, extra):
    typ = datetime.time
    if annot is not None:
        typ = Annotated[typ, annot]
    assert msgspec.json.schema(typ) == {"type": "string", **extra}


def test_date():
    assert msgspec.json.schema(datetime.date) == {
        "type": "string",
        "format": "date",
    }


def test_timedelta():
    assert msgspec.json.schema(datetime.timedelta) == {
        "type": "string",
        "format": "duration",
    }


def test_uuid():
    assert msgspec.json.schema(uuid.UUID) == {
        "type": "string",
        "format": "uuid",
    }


def test_decimal():
    assert msgspec.json.schema(decimal.Decimal) == {
        "type": "string",
        "format": "decimal",
    }


def test_newtype():
    UserId = NewType("UserId", str)
    assert msgspec.json.schema(UserId) == {"type": "string"}
    assert msgspec.json.schema(Annotated[UserId, Meta(max_length=10)]) == {
        "type": "string",
        "maxLength": 10,
    }


@pytest.mark.parametrize("kind", WRAP_KINDS)
def test_metadata_outer_wins_through_alias(kind):
    inner = Meta(
        title="inner title",
        description="inner description",
        examples=["inner"],
        extra_json_schema={"x": "inner", "inner_only": 1},
    )
    outer = Meta(
        title="outer title",
        description="outer description",
        examples=["outer"],
        extra_json_schema={"x": "outer", "outer_only": 2},
    )

    # The annotation closest to the use site wins, whether or not a NewType or
    # type alias sits between the two
    with wrapped_type(kind, Annotated[int, inner]) as typ:
        assert msgspec.json.schema(Annotated[typ, outer]) == {
            "type": "integer",
            "title": "outer title",
            "description": "outer description",
            "examples": ["outer"],
            "x": "outer",
            "inner_only": 1,
            "outer_only": 2,
        }


@pytest.mark.parametrize("kind", THREE_KINDS)
def test_metadata_three_layers_through_alias(kind):
    inner, middle, outer = three_metas()

    with layered_type(kind, inner, middle) as typ:
        # Outer beats middle beats inner; keys set by fewer layers survive, and
        # list values concatenate from inner to outer
        assert msgspec.json.schema(Annotated[typ, outer]) == {
            "type": "integer",
            "title": "outer title",
            "description": "middle description",
            "examples": ["middle"],
            "x": "outer",
            "tags": ["i", "m", "o"],
            "inner_only": 1,
            "middle_only": 2,
            "outer_only": 3,
        }


@pytest.mark.parametrize("typ", [list, tuple, List, Tuple])
def test_sequence_any(typ):
    assert msgspec.json.schema(typ) == {"type": "array"}


@pytest.mark.parametrize("cls", [list, tuple, List, Tuple])
def test_sequence_typed(cls):
    args = (int, ...) if cls in (tuple, Tuple) else int
    typ = cls[args]
    assert msgspec.json.schema(typ) == {"type": "array", "items": {"type": "integer"}}


@pytest.mark.parametrize("typ", [set, frozenset, Set, FrozenSet])
def test_set_any(typ):
    assert msgspec.json.schema(typ) == {"type": "array", "uniqueItems": True}


@pytest.mark.parametrize("cls", [set, frozenset, Set, FrozenSet])
def test_set_typed(cls):
    typ = cls[int]
    assert msgspec.json.schema(typ) == {
        "type": "array",
        "uniqueItems": True,
        "items": {"type": "integer"},
    }


@pytest.mark.parametrize("cls", [tuple, Tuple])
def test_tuple(cls):
    typ = cls[int, float, str]
    assert msgspec.json.schema(typ) == {
        "type": "array",
        "minItems": 3,
        "maxItems": 3,
        "items": False,
        "prefixItems": [
            {"type": "integer"},
            {"type": "number"},
            {"type": "string"},
        ],
    }


@pytest.mark.parametrize("cls", [tuple, Tuple])
def test_empty_tuple(cls):
    typ = cls[()]
    assert msgspec.json.schema(typ) == {
        "type": "array",
        "minItems": 0,
        "maxItems": 0,
    }


@pytest.mark.parametrize("typ", [dict, Dict])
def test_dict_any(typ):
    assert msgspec.json.schema(typ) == {"type": "object"}


@pytest.mark.parametrize("cls", [dict, Dict])
def test_dict_typed(cls):
    typ = cls[str, int]
    assert msgspec.json.schema(typ) == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }


@py315_or_later_only
def test_frozendict_any():
    assert msgspec.json.schema(frozendict) == {"type": "object"}


@py315_or_later_only
def test_frozendict_typed():
    typ = frozendict[str, bool]
    assert msgspec.json.schema(typ) == {
        "type": "object",
        "additionalProperties": {"type": "boolean"},
    }


def test_abstract_sequence():
    # Only testing one here, the main tests are in `test_inspect`
    typ = typing.Sequence[int]
    assert msgspec.json.schema(typ) == {"type": "array", "items": {"type": "integer"}}


def test_abstract_mapping():
    # Only testing one here, the main tests are in `test_inspect`
    typ = typing.MutableMapping[str, int]
    assert msgspec.json.schema(typ) == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }


def test_int_enum():
    class Example(enum.IntEnum):
        C = 1
        B = 3
        A = 2

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": [1, 2, 3]}},
    }


@pytest.mark.parametrize("base_cls", [enum.Enum, enum.IntEnum])
@pytest.mark.parametrize(
    "base_metacls", [enum.EnumMeta] + ([enum.EnumType] if PY311 else [])
)
def test_enum_with_custom_enum_metaclass(base_cls, base_metacls):
    class ChoicesMeta(base_metacls):
        """My custom enum metaclass"""

    class Example(base_cls, metaclass=ChoicesMeta):
        C = 1
        B = 3
        A = 2

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": [1, 2, 3]}},
    }


def test_enum():
    class Example(enum.Enum):
        """A docstring"""

        C = "x"
        B = "z"
        A = "y"
        ALIAS = "x"

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "description": "A docstring",
                "enum": ["x", "y", "z"],
            }
        },
    }


@pytest.mark.parametrize(
    "enum_type", [enum.Enum, enum.IntEnum, enum.Flag, enum.IntFlag]
)
def test_enum_zero_composite_and_alias_members(enum_type):
    class Example(enum_type):
        NONE = 0
        READ = 1
        WRITE = 2
        BOTH = 3
        BOTH_ALIAS = 3

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": [0, 1, 2, 3]}},
    }


@pytest.mark.parametrize("enum_type", [enum.Flag, enum.IntFlag])
@pytest.mark.parametrize("value", [0, 3])
def test_enum_single_flag_member(enum_type, value):
    Example = enum_type("Example", {"MEMBER": value})

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": [value]}},
    }


@pytest.mark.parametrize("value_type,values", [(int, [1, 2]), (str, ["a", "b"])])
def test_enum_unhashable_scalar_values(value_type, values):
    class Value(value_type):
        __hash__ = None

    class Example(enum.Enum):
        A = values[0]
        B = Value(values[1])
        ALIAS = B

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": values}},
    }


@pytest.mark.parametrize(
    "enum_type", [enum.Enum, enum.IntEnum, enum.Flag, enum.IntFlag]
)
@pytest.mark.parametrize("value", [10_000, 1 << 60])
def test_enum_large_value_aliases(enum_type, value):
    class Example(enum_type):
        # Construct equal values separately instead of reusing an integer constant.
        A = int(str(value))
        ALIAS = int(str(value))
        ALIAS2 = value

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": [value]}},
    }


@pytest.mark.parametrize("enum_type", [enum.Flag, enum.IntFlag])
@pytest.mark.parametrize("shift", [0, 60])
def test_enum_flag_expressions(enum_type, shift):
    class Example(enum_type):
        A = 1 << shift
        B = 2 << shift
        C = A | B
        D = ~A
        C_ALIAS = A | B
        D_ALIAS = ~A

    # Python 3.15 normalizes negative flag declarations during class creation.
    values = sorted({Example.D.value, 1 << shift, 2 << shift, 3 << shift})
    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": values}},
    }


def test_enum_unhashable_members():
    class Example(enum.Enum):
        __hash__ = None
        A = 1
        B = 2
        ALIAS = B

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {"Example": {"title": "Example", "enum": [1, 2]}},
    }


def test_int_literal():
    assert msgspec.json.schema(Literal[3, 1, 2]) == {"enum": [1, 2, 3]}


def test_str_literal():
    assert msgspec.json.schema(Literal["c", "a", "b"]) == {"enum": ["a", "b", "c"]}


def test_mixed_literal():
    # A Literal may mix value types; building its schema must not crash trying
    # to sort values of incomparable types (gh#1018).
    assert msgspec.json.schema(Literal[1, None]) == {"enum": [None, 1]}
    assert msgspec.json.schema(Literal[True, "yes"]) == {"enum": [True, "yes"]}


def test_struct_object():
    class Point(msgspec.Struct, forbid_unknown_fields=True):
        x: int
        y: int

    class Polygon(msgspec.Struct):
        """An example docstring"""

        vertices: list[Point]
        name: str | None = None
        metadata: dict[str, str] = {}

    assert msgspec.json.schema(Polygon) == {
        "$ref": "#/$defs/Polygon",
        "$defs": {
            "Polygon": {
                "title": "Polygon",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "vertices": {
                        "type": "array",
                        "items": {"$ref": "#/$defs/Point"},
                    },
                    "name": {
                        "anyOf": [{"type": "string"}, {"type": "null"}],
                        "default": None,
                    },
                    "metadata": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "default": {},
                    },
                },
                "required": ["vertices"],
            },
            "Point": {
                "title": "Point",
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                },
                "required": ["x", "y"],
                "additionalProperties": False,
            },
        },
    }


@pytest.mark.parametrize(
    "factory, default",
    [
        (list, []),
        (dict, {}),
        (set, []),
        (bytearray, ""),
    ],
)
def test_struct_default_factory_default(factory, default):
    class Example(msgspec.Struct):
        x: factory = msgspec.field(default_factory=factory)

    schema = msgspec.json.schema(Example)["$defs"]["Example"]
    assert schema["properties"]["x"]["default"] == default
    json.dumps(schema)


@pytest.mark.parametrize("kind", ["struct", "dataclass"])
def test_set_default_is_sorted(kind):
    names = ["e", "c", "a", "f", "b", "d"]
    default = frozenset(names)
    if kind == "struct":

        class Example(msgspec.Struct):
            x: frozenset[str] = default
            y: frozenset = frozenset({"a", 1})
            z: frozenset[int] = frozenset({2, 9})

    else:

        @dataclass
        class Example:
            x: frozenset[str] = default
            y: frozenset = frozenset({"a", 1})
            z: frozenset[int] = frozenset({2, 9})

    props = msgspec.json.schema(Example)["$defs"]["Example"]["properties"]
    assert props["x"]["default"] == sorted(names)
    assert props["z"]["default"] == [2, 9]
    # Items that can't be ordered are kept in iteration order
    assert props["y"]["default"] == list(Example().y)


def test_set_default_mapping_order():
    class Example(NamedTuple):
        groups: dict[str, set[int]] = {"z": {8, 1}, "a": {2}}

    field = msgspec.json.schema(Example)["$defs"]["Example"]["prefixItems"][0]
    assert list(field["default"].items()) == [("z", [1, 8]), ("a", [2])]


def test_set_default_nested():
    class Inner(msgspec.Struct, frozen=True):
        labels: frozenset[str]

    class Example(msgspec.Struct):
        nested: Inner = Inner(frozenset("fedcba"))
        pair: tuple[frozenset[int], frozenset] = (
            frozenset({8, 1}),
            frozenset({"x", 1}),
        )

    props = msgspec.json.schema(Example)["$defs"]["Example"]["properties"]
    assert props["nested"]["default"] == {"labels": list("abcdef")}
    assert props["pair"]["default"] == ([1, 8], list(Example().pair[1]))


def test_set_default_is_sorted_after_conversion():
    class Prices(msgspec.Struct):
        x: frozenset[decimal.Decimal] = frozenset(
            {decimal.Decimal("NaN"), decimal.Decimal("2")}
        )

    props = msgspec.json.schema(Prices)["$defs"]["Prices"]["properties"]
    assert props["x"]["default"] == ["2", "NaN"]


def test_set_default_is_sorted_without_retrying_hook():
    class Example(msgspec.Struct):
        x: complex = 1j

    calls = []

    def encode(value):
        calls.append(value)
        raise TypeError("conversion failed")

    with pytest.raises(TypeError, match="conversion failed"):
        msgspec.json.schema(
            Example, schema_hook=lambda cls: {"type": "string"}, enc_hook=encode
        )
    assert calls == [1j]


@pytest.mark.parametrize("forbid_unknown_fields", [False, True])
def test_struct_array_like(forbid_unknown_fields):
    class Example(
        msgspec.Struct, array_like=True, forbid_unknown_fields=forbid_unknown_fields
    ):
        """An example docstring"""

        a: int
        b: str
        c: list[int] = []
        d: dict[str, int] = {}

    sol = {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "description": "An example docstring",
                "type": "array",
                "prefixItems": [
                    {"type": "integer"},
                    {"type": "string"},
                    {"type": "array", "items": {"type": "integer"}, "default": []},
                    {
                        "type": "object",
                        "additionalProperties": {"type": "integer"},
                        "default": {},
                    },
                ],
                "minItems": 2,
            }
        },
    }
    if forbid_unknown_fields:
        sol["$defs"]["Example"]["maxItems"] = 4
    assert msgspec.json.schema(Example) == sol


@pytest.mark.parametrize(
    "tag, min_items, payload",
    [(False, 0, b"[]"), (True, 1, b'["Example"]')],
)
def test_struct_array_like_all_fields_optional(tag, min_items, payload):
    class Example(msgspec.Struct, array_like=True, tag=tag):
        a: int = 1
        b: list[int] = msgspec.field(default_factory=list)

    schema = msgspec.json.schema(Example)["$defs"]["Example"]
    assert msgspec.json.decode(payload, type=Example) == Example()
    assert schema["minItems"] == min_items


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), -float("inf"), 1.5, -0.0, 1e300]
)
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "kind", ["struct", "struct-array", "dataclass", "attrs", "namedtuple"]
)
def test_field_default_json_values(value, nested, kind):
    if nested:

        class Inner(msgspec.Struct, frozen=True):
            data: Any

        default = Inner(
            {"items": [value, (value,)], "finite": 0, "text": "nan", "null": None}
        )
    else:
        default = value

    if kind.startswith("struct"):
        Example = msgspec.defstruct(
            "Example", [("value", Any, default)], array_like=kind == "struct-array"
        )
    elif kind == "dataclass":

        @dataclass
        class Example:
            value: Any = default
    elif kind == "attrs":
        attrs = pytest.importorskip("attrs")
        Example = attrs.make_class(
            "Example", {"value": attrs.field(default=default, type=Any)}
        )
    else:
        Example = namedtuple("Example", ["value"], defaults=[default])

    schema = msgspec.json.schema(Example)
    component = schema["$defs"]["Example"]
    field = (
        component["prefixItems"][0]
        if kind in ("struct-array", "namedtuple")
        else component["properties"]["value"]
    )
    assert "default" in field
    assert json.loads(
        json.dumps(field["default"], allow_nan=False)
    ) == msgspec.json.decode(msgspec.json.encode(default))
    json.dumps(schema, allow_nan=False)
    assert Example().value is default


@pytest.mark.parametrize("value", [1.5, float("nan"), float("inf"), -float("inf")])
def test_field_default_deep_json_values(value):
    default = value
    for _ in range(200):
        default = [{"item": (default,)}]

    class Inner(msgspec.Struct, frozen=True):
        data: Any

    class Example(msgspec.Struct):
        value: Inner = Inner(default)

    schema = msgspec.json.schema(Example)
    result = schema["$defs"]["Example"]["properties"]["value"]["default"]["data"]
    original = default
    for _ in range(200):
        assert isinstance(result[0]["item"], tuple)
        result = result[0]["item"][0]
        original = original[0]["item"][0]
    assert original is value
    assert result == (value if math.isfinite(value) else None)
    json.dumps(schema, allow_nan=False)


@pytest.mark.parametrize(
    "default",
    [
        [float("nan")],
        {"number": float("inf")},
        [1.5, {"nested": [float("nan"), -float("inf")]}],
        {"nested": ([float("nan")], {"finite": [1.0, 2.0]})},
        {"finite": [1.0, {"number": 2.0}]},
    ],
)
def test_schema_enum_default_containers_are_not_mutated(default):
    class E(enum.Enum):
        A = default

    class Example(msgspec.Struct):
        value: Any = E.A

    def mutable_container_ids(value):
        found = set()
        if isinstance(value, dict):
            found.add(id(value))
            children = value.values()
        elif isinstance(value, (list, tuple)):
            if isinstance(value, list):
                found.add(id(value))
            children = value
        else:
            return found
        for child in children:
            found.update(mutable_container_ids(child))
        return found

    before = repr(default)
    expected = msgspec.json.decode(msgspec.json.encode(default))
    schema = msgspec.json.schema(Example)
    result = schema["$defs"]["Example"]["properties"]["value"]["default"]

    assert repr(default) == before
    assert E.A.value is default
    assert mutable_container_ids(result).isdisjoint(mutable_container_ids(default))
    assert json.loads(json.dumps(result, allow_nan=False)) == expected
    assert msgspec.json.schema(Example) == schema


@pytest.mark.parametrize("container", [list, tuple])
@pytest.mark.parametrize("reported_length", [0, 4])
def test_schema_enum_default_does_not_depend_on_container_length(
    container, reported_length
):
    class InaccurateLength(container):
        def __len__(self):
            return reported_length

    default = InaccurateLength([1.25, float("inf")])

    class E(enum.Enum):
        A = default

    Example = namedtuple("Example", "value", defaults=[E.A])
    before = repr(default)
    expected = msgspec.json.decode(msgspec.json.encode(E.A))
    schema = msgspec.json.schema(Example)
    result = schema["$defs"]["Example"]["prefixItems"][0]["default"]

    assert json.loads(json.dumps(result, allow_nan=False)) == expected == [1.25, None]
    assert isinstance(result, container)
    assert repr(default) == before
    assert E.A.value is default
    assert result is not default
    assert msgspec.json.schema(Example) == schema


@pytest.mark.parametrize("as_enum", [False, True])
def test_schema_default_converts_nonfinite_dict_keys(as_enum):
    value = {float("inf"): float("nan"), -float("inf"): [float("inf")]}
    value[float("nan")] = (1.25,)
    if as_enum:

        class E(enum.Enum):
            A = value

        default = E.A
    else:
        default = value

    Example = namedtuple("Example", "value", defaults=[default])
    schema = msgspec.json.schema(Example)
    result = schema["$defs"]["Example"]["prefixItems"][0]["default"]
    assert result == {"inf": None, "-inf": [None], "nan": (1.25,)}
    assert json.loads(json.dumps(result, allow_nan=False)) == msgspec.json.decode(
        msgspec.json.encode(default)
    )
    assert math.isnan(value[float("inf")])
    if as_enum:
        assert msgspec.to_builtins(default, str_keys=True) is value


def test_nonfinite_schema_default_does_not_change_value_conversion():
    value = float("nan")
    default = {"items": [value, (float("inf"),)]}

    class Inner(msgspec.Struct, frozen=True):
        data: Any

    class Example(msgspec.Struct):
        value: Inner = Inner(default)

    msgspec.json.schema(Example)
    assert math.isnan(default["items"][0])
    assert default["items"][1] == (float("inf"),)
    builtins = msgspec.to_builtins(Example())
    assert math.isnan(builtins["value"]["data"]["items"][0])
    assert msgspec.json.decode(msgspec.json.encode(Example())) == {
        "value": {"data": {"items": [None, [None]]}}
    }


@pytest.mark.parametrize("source", ["metadata", "schema-hook"])
def test_schema_default_conversion_does_not_rewrite_user_schema(source):
    value = float("inf")
    custom_schema = {"default": value}
    if source == "metadata":
        schema = msgspec.json.schema(
            Annotated[int, Meta(extra_json_schema=custom_schema)]
        )
    else:
        schema = msgspec.json.schema(complex, schema_hook=lambda cls: custom_schema)
    assert schema["default"] is value
    assert custom_schema == {"default": value}


def test_schema_does_not_call_custom_default_factory():
    calls = []

    def factory():
        calls.append(True)
        return float("nan")

    class Example(msgspec.Struct):
        value: float = msgspec.field(default_factory=factory)

    schema = msgspec.json.schema(Example)
    assert "default" not in schema["$defs"]["Example"]["properties"]["value"]
    assert calls == []


@pytest.mark.parametrize("tag", [False, True])
@pytest.mark.parametrize("forbid_unknown_fields", [False, True])
def test_struct_array_like_no_fields(tag, forbid_unknown_fields):
    class Example(
        msgspec.Struct,
        array_like=True,
        tag=tag,
        forbid_unknown_fields=forbid_unknown_fields,
    ):
        pass

    expected = {"title": "Example", "type": "array", "minItems": int(tag)}
    if tag:
        expected["prefixItems"] = [{"enum": ["Example"]}]
    if forbid_unknown_fields:
        expected["maxItems"] = int(tag)

    assert msgspec.json.schema(Example)["$defs"]["Example"] == expected
    schemas, components = msgspec.json.schema_components([Example])
    assert schemas == ({"$ref": "#/$defs/Example"},)
    assert components == {"Example": expected}
    payload = b'["Example"]' if tag else b"[]"
    assert msgspec.json.decode(payload, type=Example) == Example()


def test_struct_no_fields():
    class Example(msgspec.Struct):
        pass

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "type": "object",
                "properties": {},
                "required": [],
            }
        },
    }


def test_struct_object_tagged():
    class Point(msgspec.Struct, tag=True):
        x: int
        y: int

    assert msgspec.json.schema(Point) == {
        "$ref": "#/$defs/Point",
        "$defs": {
            "Point": {
                "title": "Point",
                "type": "object",
                "properties": {
                    "type": {"enum": ["Point"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                },
                "required": ["type", "x", "y"],
            }
        },
    }


def test_struct_array_tagged():
    class Point(msgspec.Struct, tag=True, array_like=True):
        x: int
        y: int

    assert msgspec.json.schema(Point) == {
        "$ref": "#/$defs/Point",
        "$defs": {
            "Point": {
                "title": "Point",
                "type": "array",
                "prefixItems": [
                    {"enum": ["Point"]},
                    {"type": "integer"},
                    {"type": "integer"},
                ],
                "minItems": 3,
            }
        },
    }


def test_struct_keyword_only():
    class Base(msgspec.Struct, kw_only=True):
        x: int = 1
        y: int
        z: int = 2

    class Test(Base):
        a: int
        b: int = 0

    assert msgspec.json.schema(Test) == {
        "$ref": "#/$defs/Test",
        "$defs": {
            "Test": {
                "title": "Test",
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer", "default": 0},
                    "x": {"type": "integer", "default": 1},
                    "y": {"type": "integer"},
                    "z": {"type": "integer", "default": 2},
                },
                "required": ["a", "y"],
            }
        },
    }


def test_struct_array_keyword_only():
    class Base(msgspec.Struct, kw_only=True, array_like=True):
        x: int = 1
        y: int
        z: int = 2

    class Test(Base):
        a: int
        b: int = 0

    assert msgspec.json.schema(Test) == {
        "$ref": "#/$defs/Test",
        "$defs": {
            "Test": {
                "title": "Test",
                "type": "array",
                "prefixItems": [
                    {"type": "integer"},
                    {"type": "integer", "default": 0},
                    {"type": "integer", "default": 1},
                    {"type": "integer"},
                    {"type": "integer", "default": 2},
                ],
                "minItems": 4,
            }
        },
    }


def test_typing_namedtuple():
    class Example(NamedTuple):
        """An example docstring"""

        a: str
        b: bool
        c: int = 0

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "description": "An example docstring",
                "type": "array",
                "prefixItems": [
                    {"type": "string"},
                    {"type": "boolean"},
                    {"type": "integer", "default": 0},
                ],
                "minItems": 2,
                "maxItems": 3,
            }
        },
    }


def test_collections_namedtuple():
    Example = namedtuple("Example", ["a", "b", "c"], defaults=(0,))

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "type": "array",
                "prefixItems": [{}, {}, {"default": 0}],
                "minItems": 2,
                "maxItems": 3,
            }
        },
    }


@pytest.mark.parametrize("typed", [False, True])
def test_namedtuple_no_fields(typed):
    if typed:

        class Example(NamedTuple):
            pass

    else:
        Example = namedtuple("Example", [])

    expected = {"title": "Example", "type": "array", "minItems": 0, "maxItems": 0}
    assert msgspec.json.schema(Example)["$defs"]["Example"] == expected
    schemas, components = msgspec.json.schema_components([Example])
    assert schemas == ({"$ref": "#/$defs/Example"},)
    assert components == {"Example": expected}
    assert msgspec.json.decode(b"[]", type=Example) == Example()


def test_generic_namedtuple():
    NamedTuple = pytest.importorskip("typing_extensions").NamedTuple

    class Ex(NamedTuple, Generic[T]):
        """An example docstring"""

        x: T
        y: list[T]

    assert msgspec.json.schema(Ex) == {
        "$ref": "#/$defs/Ex",
        "$defs": {
            "Ex": {
                "title": "Ex",
                "description": "An example docstring",
                "type": "array",
                "prefixItems": [{}, {"type": "array"}],
                "minItems": 2,
                "maxItems": 2,
            },
        },
    }

    assert msgspec.json.schema(Ex[int]) == {
        "$ref": "#/$defs/Ex_int_",
        "$defs": {
            "Ex_int_": {
                "title": "Ex[int]",
                "description": "An example docstring",
                "type": "array",
                "prefixItems": [
                    {"type": "integer"},
                    {"type": "array", "items": {"type": "integer"}},
                ],
                "minItems": 2,
                "maxItems": 2,
            },
        },
    }


@pytest.mark.parametrize("use_typing_extensions", [False, True])
def test_typeddict(use_typing_extensions):
    if use_typing_extensions:
        tex = pytest.importorskip("typing_extensions")
        cls = tex.TypedDict
    else:
        cls = TypedDict

    class Example(cls):
        """An example docstring"""

        a: str
        b: bool
        c: int

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "a": {"type": "string"},
                    "b": {"type": "boolean"},
                    "c": {"type": "integer"},
                },
                "required": ["a", "b", "c"],
            }
        },
    }


@pytest.mark.parametrize("use_typing_extensions", [False, True])
def test_typeddict_optional(use_typing_extensions):
    if use_typing_extensions:
        tex = pytest.importorskip("typing_extensions")
        cls = tex.TypedDict
    else:
        cls = TypedDict

    class Base(cls):
        a: str
        b: bool

    class Example(Base, total=False):
        """An example docstring"""

        c: int

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "a": {"type": "string"},
                    "b": {"type": "boolean"},
                    "c": {"type": "integer"},
                },
                "required": ["a", "b"],
            }
        },
    }


def test_generic_typeddict():
    TypedDict = pytest.importorskip("typing_extensions").TypedDict

    class Ex(TypedDict, Generic[T]):
        """An example docstring"""

        x: T
        y: list[T]

    assert msgspec.json.schema(Ex) == {
        "$ref": "#/$defs/Ex",
        "$defs": {
            "Ex": {
                "title": "Ex",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "x": {},
                    "y": {"type": "array"},
                },
                "required": ["x", "y"],
            },
        },
    }

    assert msgspec.json.schema(Ex[int]) == {
        "$ref": "#/$defs/Ex_int_",
        "$defs": {
            "Ex_int_": {
                "title": "Ex[int]",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["x", "y"],
            },
        },
    }


@pytest.mark.parametrize("module", ["dataclasses", "attrs"])
def test_dataclass_or_attrs(module):
    m = pytest.importorskip(module)
    if module == "attrs":
        decorator = m.define
        factory_default = m.field(factory=dict)
    else:
        decorator = m.dataclass
        factory_default = m.field(default_factory=dict)

    @decorator
    class Point:
        x: int
        y: int

    @decorator
    class Polygon:
        """An example docstring"""

        vertices: list[Point]
        name: str | None = None
        metadata: dict[str, str] = factory_default

    assert msgspec.json.schema(Polygon) == {
        "$ref": "#/$defs/Polygon",
        "$defs": {
            "Polygon": {
                "title": "Polygon",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "vertices": {
                        "type": "array",
                        "items": {"$ref": "#/$defs/Point"},
                    },
                    "name": {
                        "anyOf": [{"type": "string"}, {"type": "null"}],
                        "default": None,
                    },
                    "metadata": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "default": {},
                    },
                },
                "required": ["vertices"],
            },
            "Point": {
                "title": "Point",
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                },
                "required": ["x", "y"],
            },
        },
    }


def test_attrs_without_annotations():
    attrs = pytest.importorskip("attrs")

    @attrs.define(auto_attribs=False)
    class Example:
        a = attrs.field()
        b = attrs.field(type=int)
        c: str = attrs.field()
        d = attrs.field(default=1)

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "title": "Example",
                "type": "object",
                "properties": {
                    "a": {},
                    "b": {"type": "integer"},
                    "c": {"type": "string"},
                    "d": {"default": 1},
                },
                "required": ["a", "b", "c"],
            }
        },
    }


@pytest.mark.parametrize("module", ["dataclasses", "attrs"])
def test_generic_dataclass_or_attrs(module):
    m = pytest.importorskip(module)
    decorator = m.define if module == "attrs" else m.dataclass

    @decorator
    class Ex(Generic[T]):
        """An example docstring"""

        x: T
        y: list[T]

    assert msgspec.json.schema(Ex) == {
        "$ref": "#/$defs/Ex",
        "$defs": {
            "Ex": {
                "title": "Ex",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "x": {},
                    "y": {"type": "array"},
                },
                "required": ["x", "y"],
            },
        },
    }

    assert msgspec.json.schema(Ex[int]) == {
        "$ref": "#/$defs/Ex_int_",
        "$defs": {
            "Ex_int_": {
                "title": "Ex[int]",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["x", "y"],
            },
        },
    }


def test_optional_struct_null_last():
    class Example(msgspec.Struct):
        x: int

    assert msgspec.json.schema(Optional[Example]) == {
        "anyOf": [{"$ref": "#/$defs/Example"}, {"type": "null"}],
        "$defs": {
            "Example": {
                "title": "Example",
                "type": "object",
                "properties": {"x": {"type": "integer"}},
                "required": ["x"],
            }
        },
    }


def test_optional_union_null_last():
    assert msgspec.json.schema(Union[int, None, str]) == {
        "anyOf": [{"type": "integer"}, {"type": "string"}, {"type": "null"}],
    }


@pytest.mark.parametrize("use_union_operator", [False, True])
def test_union(use_union_operator):
    class Example(msgspec.Struct):
        x: int
        y: int

    if use_union_operator:
        typ = int | str | Example
    else:
        typ = Union[int, str, Example]

    assert msgspec.json.schema(typ) == {
        "anyOf": [
            {"type": "integer"},
            {"type": "string"},
            {"$ref": "#/$defs/Example"},
        ],
        "$defs": {
            "Example": {
                "title": "Example",
                "type": "object",
                "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
                "required": ["x", "y"],
            }
        },
    }


def test_struct_tagged_union():
    class Point(msgspec.Struct, tag=True):
        x: int
        y: int

    class Point3D(Point):
        z: int

    assert msgspec.json.schema(Point | Point3D) == {
        "anyOf": [{"$ref": "#/$defs/Point"}, {"$ref": "#/$defs/Point3D"}],
        "discriminator": {
            "mapping": {"Point": "#/$defs/Point", "Point3D": "#/$defs/Point3D"},
            "propertyName": "type",
        },
        "$defs": {
            "Point": {
                "properties": {
                    "type": {"enum": ["Point"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                },
                "required": ["type", "x", "y"],
                "title": "Point",
                "type": "object",
            },
            "Point3D": {
                "properties": {
                    "type": {"enum": ["Point3D"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "z": {"type": "integer"},
                },
                "required": ["type", "x", "y", "z"],
                "title": "Point3D",
                "type": "object",
            },
        },
    }
    assert msgspec.json.schema(Point | Point3D) == msgspec.json.schema(
        Union[Point, Point3D]
    )


def test_struct_tagged_union_with_none():
    class Point(msgspec.Struct, tag=True):
        x: int
        y: int

    class Point3D(Point):
        z: int

    schema = msgspec.json.schema(Union[Point, Point3D, None])
    assert schema["anyOf"] == [
        {
            "anyOf": [{"$ref": "#/$defs/Point"}, {"$ref": "#/$defs/Point3D"}],
            "discriminator": {
                "mapping": {"Point": "#/$defs/Point", "Point3D": "#/$defs/Point3D"},
                "propertyName": "type",
            },
        },
        {"type": "null"},
    ]
    assert "discriminator" not in schema


def test_struct_tagged_union_mixed_types():
    class Point(msgspec.Struct, tag=True):
        x: int
        y: int

    class Point3D(Point):
        z: int

    assert msgspec.json.schema(Point | Point3D | int | float) == {
        "anyOf": [
            {"type": "integer"},
            {"type": "number"},
            {
                "anyOf": [{"$ref": "#/$defs/Point"}, {"$ref": "#/$defs/Point3D"}],
                "discriminator": {
                    "mapping": {"Point": "#/$defs/Point", "Point3D": "#/$defs/Point3D"},
                    "propertyName": "type",
                },
            },
        ],
        "$defs": {
            "Point": {
                "properties": {
                    "type": {"enum": ["Point"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                },
                "required": ["type", "x", "y"],
                "title": "Point",
                "type": "object",
            },
            "Point3D": {
                "properties": {
                    "type": {"enum": ["Point3D"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "z": {"type": "integer"},
                },
                "required": ["type", "x", "y", "z"],
                "title": "Point3D",
                "type": "object",
            },
        },
    }


def test_struct_tagged_union_with_none_and_other():
    class Point(msgspec.Struct, tag=True):
        x: int
        y: int

    class Point3D(Point):
        z: int

    schema = msgspec.json.schema(Union[Point, Point3D, int, None])
    assert schema["anyOf"] == [
        {"type": "integer"},
        {
            "anyOf": [{"$ref": "#/$defs/Point"}, {"$ref": "#/$defs/Point3D"}],
            "discriminator": {
                "mapping": {"Point": "#/$defs/Point", "Point3D": "#/$defs/Point3D"},
                "propertyName": "type",
            },
        },
        {"type": "null"},
    ]
    assert "discriminator" not in schema


def test_optional_union_null_member_metadata_preserved():
    NullWithMeta = Annotated[None, msgspec.Meta(description="explicitly unset")]

    assert msgspec.json.schema(Union[int, NullWithMeta]) == {
        "anyOf": [
            {"type": "integer"},
            {"type": "null", "description": "explicitly unset"},
        ],
    }


def test_struct_array_union():
    class Point(msgspec.Struct, array_like=True, tag=True):
        x: int
        y: int

    class Point3D(Point):
        z: int

    assert msgspec.json.schema(Point | Point3D) == {
        "anyOf": [{"$ref": "#/$defs/Point"}, {"$ref": "#/$defs/Point3D"}],
        "$defs": {
            "Point": {
                "minItems": 3,
                "prefixItems": [
                    {"enum": ["Point"]},
                    {"type": "integer"},
                    {"type": "integer"},
                ],
                "title": "Point",
                "type": "array",
            },
            "Point3D": {
                "minItems": 4,
                "prefixItems": [
                    {"enum": ["Point3D"]},
                    {"type": "integer"},
                    {"type": "integer"},
                    {"type": "integer"},
                ],
                "title": "Point3D",
                "type": "array",
            },
        },
    }


def test_struct_unset_fields():
    class Ex(msgspec.Struct):
        x: int | msgspec.UnsetType = msgspec.UNSET

    assert msgspec.json.schema(Ex) == {
        "$ref": "#/$defs/Ex",
        "$defs": {
            "Ex": {
                "properties": {"x": {"type": "integer"}},
                "required": [],
                "title": "Ex",
                "type": "object",
            }
        },
    }


def test_generic_struct():
    class Ex(msgspec.Struct, Generic[T]):
        """An example docstring"""

        x: T
        y: list[T]

    assert msgspec.json.schema(Ex) == {
        "$ref": "#/$defs/Ex",
        "$defs": {
            "Ex": {
                "title": "Ex",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "x": {},
                    "y": {"type": "array"},
                },
                "required": ["x", "y"],
            },
        },
    }

    assert msgspec.json.schema(Ex[int]) == {
        "$ref": "#/$defs/Ex_int_",
        "$defs": {
            "Ex_int_": {
                "title": "Ex[int]",
                "description": "An example docstring",
                "type": "object",
                "properties": {
                    "x": {"type": "integer"},
                    "y": {"type": "array", "items": {"type": "integer"}},
                },
                "required": ["x", "y"],
            },
        },
    }


def test_generic_struct_tagged_union():
    class Point(msgspec.Struct, Generic[T], tag=True):
        x: T
        y: T

    class Point3D(Point[T]):
        z: T

    sol = {
        "anyOf": [{"$ref": "#/$defs/Point_int_"}, {"$ref": "#/$defs/Point3D_int_"}],
        "discriminator": {
            "mapping": {
                "Point": "#/$defs/Point_int_",
                "Point3D": "#/$defs/Point3D_int_",
            },
            "propertyName": "type",
        },
        "$defs": {
            "Point_int_": {
                "properties": {
                    "type": {"enum": ["Point"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                },
                "required": ["type", "x", "y"],
                "title": "Point[int]",
                "type": "object",
            },
            "Point3D_int_": {
                "properties": {
                    "type": {"enum": ["Point3D"]},
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "z": {"type": "integer"},
                },
                "required": ["type", "x", "y", "z"],
                "title": "Point3D[int]",
                "type": "object",
            },
        },
    }
    res = msgspec.json.schema(Point[int] | Point3D[int])
    assert res == sol


@pytest.mark.parametrize(
    "field, constraint",
    [
        ("ge", "minimum"),
        ("gt", "exclusiveMinimum"),
        ("le", "maximum"),
        ("lt", "exclusiveMaximum"),
        ("multiple_of", "multipleOf"),
    ],
)
def test_numeric_metadata(field, constraint):
    typ = Annotated[int, Meta(**{field: 2})]
    assert msgspec.json.schema(typ) == {"type": "integer", constraint: 2}


@pytest.mark.parametrize(
    "field, val, constraint",
    [
        ("pattern", "[a-z]*", "pattern"),
        ("min_length", 0, "minLength"),
        ("max_length", 3, "maxLength"),
    ],
)
def test_string_metadata(field, val, constraint):
    typ = Annotated[str, Meta(**{field: val})]
    assert msgspec.json.schema(typ) == {"type": "string", constraint: val}


@pytest.mark.parametrize(
    "field, val, constraint",
    [
        ("pattern", "[a-z]*", "pattern"),
        ("min_length", 0, "minLength"),
        ("max_length", 3, "maxLength"),
    ],
)
def test_dict_key_metadata(field, val, constraint):
    typ = Annotated[str, Meta(**{field: val})]
    assert msgspec.json.schema(dict[typ, int]) == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
        "propertyNames": {constraint: val},
    }


@pytest.mark.parametrize(
    "meta, property_names",
    [
        (Meta(title="key"), {"title": "key"}),
        (
            Meta(title="key", pattern="^A$"),
            {"title": "key", "pattern": "^A$"},
        ),
    ],
)
def test_dict_key_metadata_with_schema_metadata(meta, property_names):
    typ = Annotated[str, meta]
    assert msgspec.json.schema(dict[typ, int]) == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
        "propertyNames": property_names,
    }


@pytest.mark.parametrize("annotated", [False, True])
def test_dict_string_literal_key_schema(annotated):
    key_type = Literal["apple", "banana"]
    if annotated:
        key_type = Annotated[key_type, Meta(title="fruit")]

    typ = dict[key_type, int]
    schema = msgspec.json.schema(typ)
    expected = {"enum": ["apple", "banana"]}
    if annotated:
        expected["title"] = "fruit"
    assert schema["propertyNames"] == expected
    assert schema["additionalProperties"] == {"type": "integer"}
    assert msgspec.json.decode(b'{"apple": 1}', type=typ) == {"apple": 1}
    with pytest.raises(msgspec.ValidationError, match="Invalid enum value"):
        msgspec.json.decode(b'{"carrot": 1}', type=typ)


@pytest.mark.parametrize("annotated", [False, True])
@pytest.mark.parametrize(
    "key_type, property_names",
    [
        (
            Literal["apple"] | Literal["banana"],
            {"anyOf": [{"enum": ["apple"]}, {"enum": ["banana"]}]},
        ),
        (
            Annotated[Literal["apple"], Meta(title="fruit")] | Literal["banana"],
            {
                "anyOf": [
                    {"title": "fruit", "enum": ["apple"]},
                    {"enum": ["banana"]},
                ]
            },
        ),
        (
            Annotated[Literal["apple"] | Literal["banana"], Meta(title="fruit")]
            | Literal["cherry"],
            {
                "anyOf": [
                    {
                        "title": "fruit",
                        "anyOf": [{"enum": ["apple"]}, {"enum": ["banana"]}],
                    },
                    {"enum": ["cherry"]},
                ]
            },
        ),
    ],
)
def test_dict_string_union_key_schema(key_type, property_names, annotated):
    if annotated:
        key_type = Annotated[key_type, Meta(description="allowed keys")]
        property_names = {"description": "allowed keys", **property_names}

    typ = dict[key_type, int]
    schema = msgspec.json.schema(typ)
    assert schema["propertyNames"] == property_names
    assert msgspec.json.decode(b'{"apple": 1, "banana": 2}', type=typ) == {
        "apple": 1,
        "banana": 2,
    }
    with pytest.raises(msgspec.ValidationError):
        msgspec.json.decode(b'{"carrot": 1}', type=typ)


@pytest.mark.parametrize("base", [enum.Enum, str])
@pytest.mark.parametrize("annotated", [False, True])
def test_dict_string_enum_key_schema(base, annotated):
    if base is str:

        class Fruit(str, enum.Enum):
            APPLE = "apple"
            BANANA = "banana"

    else:

        class Fruit(enum.Enum):
            APPLE = "apple"
            BANANA = "banana"

    key_type = Fruit
    if annotated:
        key_type = Annotated[key_type, Meta(title="fruit")]

    typ = dict[key_type, int]
    schema = msgspec.json.schema(typ)
    expected = {"$ref": "#/$defs/Fruit"}
    if annotated:
        expected["title"] = "fruit"
    assert schema["propertyNames"] == expected
    assert schema["$defs"]["Fruit"]["enum"] == ["apple", "banana"]
    assert msgspec.json.decode(b'{"apple": 1}', type=typ) == {Fruit.APPLE: 1}
    with pytest.raises(msgspec.ValidationError, match="Invalid enum value"):
        msgspec.json.decode(b'{"carrot": 1}', type=typ)


def test_dict_integer_keys_do_not_use_string_property_names():
    class Number(enum.IntEnum):
        ONE = 1
        TWO = 2

    for key_type in (Literal[1, 2], Number, Literal["a"] | int):
        schema = msgspec.json.schema(dict[key_type, int])
        assert "propertyNames" not in schema


@pytest.mark.parametrize("key_type", [Any, float, bytes])
def test_dict_non_string_non_int_keys_have_no_property_names(key_type):
    assert msgspec.json.schema(dict[key_type, int]) == {
        "type": "object",
        "additionalProperties": {"type": "integer"},
    }


@pytest.mark.parametrize(
    "key_type, extra",
    [
        (int, {}),
        (Annotated[int, Meta(ge=0, title="id")], {"title": "id"}),
        (
            Annotated[int, Meta(description="key", examples=[1, -2])],
            {"description": "key", "examples": ["1", "-2"]},
        ),
        (
            Annotated[int, Meta(extra_json_schema={"type": "integer", "title": "k"})],
            {"title": "k"},
        ),
        (
            Annotated[int, Meta(extra_json_schema={"enum": [1, -2, "x"]})],
            {"enum": ["1", "-2", "x"]},
        ),
        (
            Annotated[int, Meta(extra_json_schema={"enum": (1, 2)})],
            {"enum": ["1", "2"]},
        ),
        (
            Annotated[int, Meta(extra_json_schema={"examples": (4, -5)})],
            {"examples": ["4", "-5"]},
        ),
        (
            Annotated[int, Meta(extra_json_schema={"const": 3})],
            {"const": "3"},
        ),
        (
            Annotated[int, Meta(extra_json_schema={"examples": 5})],
            {"examples": 5},
        ),
    ],
)
def test_dict_int_key_schema(key_type, extra):
    assert msgspec.json.schema(dict[key_type, str]) == {
        "type": "object",
        "additionalProperties": {"type": "string"},
        "propertyNames": {
            "pattern": "^-?(0|[1-9][0-9]*)$",
            "not": {"pattern": "[^0-9-]"},
            **extra,
        },
    }


@pytest.mark.parametrize(
    "extra, expected",
    [
        ({"pattern": "^42$"}, {"pattern": "^42$"}),
        (
            {"pattern": "^-?(0|[1-9][0-9]*)$"},
            {"pattern": "^-?(0|[1-9][0-9]*)$"},
        ),
        (
            {"not": {"const": "0"}},
            {
                "pattern": "^-?(0|[1-9][0-9]*)$",
                "not": {"const": "0"},
                "allOf": [{"not": {"pattern": "[^0-9-]"}}],
            },
        ),
        (
            {"not": {"const": "0"}, "allOf": [{"maxLength": 2}]},
            {
                "pattern": "^-?(0|[1-9][0-9]*)$",
                "not": {"const": "0"},
                "allOf": [{"maxLength": 2}, {"not": {"pattern": "[^0-9-]"}}],
            },
        ),
    ],
)
def test_dict_int_key_schema_pattern_overrides(extra, expected):
    key_type = Annotated[int, Meta(extra_json_schema=extra)]
    assert msgspec.json.schema(dict[key_type, str])["propertyNames"] == expected


@pytest.mark.parametrize("all_of", [None, []])
def test_dict_int_key_schema_preserves_invalid_all_of(all_of):
    extra = {"not": {"const": "0"}, "allOf": all_of}
    key_type = Annotated[int, Meta(extra_json_schema=extra)]
    assert msgspec.json.schema(dict[key_type, str])["propertyNames"] == {
        "pattern": "^-?(0|[1-9][0-9]*)$",
        **extra,
    }


def test_dict_int_key_schema_int_enum_examples():
    class Color(enum.IntEnum):
        RED = 1
        BLUE = -2

    key_type = Annotated[int, Meta(examples=[Color.RED, Color.BLUE])]
    schema = msgspec.json.schema(dict[key_type, str])
    examples = schema["propertyNames"]["examples"]
    assert examples == ["1", "-2"]
    encoded = msgspec.json.encode({Color.RED: "a", Color.BLUE: "b"})
    assert list(json.loads(encoded)) == examples


@pytest.mark.parametrize("stored, converted", [(137, 1), (-419, None)])
def test_dict_int_key_schema_int_enum_examples_with_int_override(stored, converted):
    class Number(enum.IntEnum):
        ITEM = stored

        def __int__(self):
            if converted is None:
                raise AssertionError("unexpected integer conversion")
            return converted

    encoded = msgspec.json.encode({Number.ITEM: "x"})
    key_names = list(json.loads(encoded))
    assert key_names == [str(stored)]

    key_type = Annotated[int, Meta(examples=[Number.ITEM])]
    schema = msgspec.json.schema(dict[key_type, str])
    assert schema["propertyNames"]["examples"] == key_names


@pytest.mark.parametrize(
    "key",
    ["0", "-0", "7", "-12", "10000000000000000000000", "", "-", "+1", "01", "-01"]
    + ["1.0", "1e3", " 1", "1 ", "1\n", "abc"],
)
def test_dict_int_key_property_names_match_decoder(key):
    property_names = msgspec.json.schema(dict[int, str])["propertyNames"]
    try:
        msgspec.json.decode(json.dumps({key: "x"}).encode(), type=dict[int, str])
    except msgspec.ValidationError:
        decodes = False
    else:
        decodes = True
    matches_pattern = re.search(property_names["pattern"], key) is not None
    has_invalid_chars = re.search(property_names["not"]["pattern"], key) is not None
    assert (matches_pattern and not has_invalid_chars) == decodes


@py315_or_later_only
def test_frozendict_string_literal_key_schema():
    typ = frozendict[Literal["apple", "banana"], int]
    schema = msgspec.json.schema(typ)
    assert schema["propertyNames"] == {"enum": ["apple", "banana"]}
    assert msgspec.json.decode(b'{"apple": 1}', type=typ) == frozendict(apple=1)


@pytest.mark.parametrize("typ", [bytes, bytearray, memoryview])
@pytest.mark.parametrize(
    "field, n, constraint",
    [("min_length", 2, "minLength"), ("max_length", 7, "maxLength")],
)
def test_binary_metadata(typ, field, n, constraint):
    n2 = len(b64encode(b"x" * n))
    typ = Annotated[typ, Meta(**{field: n})]
    assert msgspec.json.schema(typ) == {
        "type": "string",
        constraint: n2,
        "contentEncoding": "base64",
    }


@pytest.mark.parametrize("typ", [list, tuple])
@pytest.mark.parametrize(
    "field, constraint",
    [("min_length", "minItems"), ("max_length", "maxItems")],
)
def test_array_metadata(typ, field, constraint):
    typ = Annotated[typ, Meta(**{field: 2})]
    assert msgspec.json.schema(typ) == {"type": "array", constraint: 2}


@pytest.mark.parametrize("typ", [set, frozenset])
@pytest.mark.parametrize(
    "field, constraint",
    [("min_length", "minItems"), ("max_length", "maxItems")],
)
def test_set_metadata(typ, field, constraint):
    typ = Annotated[typ[int], Meta(**{field: 2})]
    assert msgspec.json.schema(typ) == {
        "type": "array",
        "uniqueItems": True,
        "items": {"type": "integer"},
        constraint: 2,
    }


@pytest.mark.parametrize(
    "field, constraint",
    [("min_length", "minProperties"), ("max_length", "maxProperties")],
)
def test_object_metadata(field, constraint):
    typ = Annotated[dict, Meta(**{field: 2})]
    assert msgspec.json.schema(typ) == {"type": "object", constraint: 2}


def test_generic_metadata():
    typ = Annotated[
        int,
        Meta(
            title="the title",
            description="the description",
            examples=[1, 2, 3],
            extra_json_schema={"title": "an override", "default": 1},
        ),
    ]
    assert msgspec.json.schema(typ) == {
        "type": "integer",
        "title": "an override",
        "description": "the description",
        "examples": [1, 2, 3],
        "default": 1,
    }


@pytest.mark.parametrize("name", ["", "Node"])
@pytest.mark.parametrize("recursive", [False, True])
@pytest.mark.parametrize("ref_template", ["#/$defs/{name}", "#/components/{name}"])
def test_component_name_references(name, recursive, ref_template):
    fields = '[("child", "Node | None", None)]' if recursive else '[("value", int)]'
    code = f"import msgspec\nNode = msgspec.defstruct({name!r}, {fields})"
    ref = {"$ref": ref_template.format(name=name)}
    properties = (
        {"child": {"anyOf": [ref, {"type": "null"}], "default": None}}
        if recursive
        else {"value": {"type": "integer"}}
    )
    expected = {
        name: {
            "title": name,
            "type": "object",
            "properties": properties,
            "required": [] if recursive else ["value"],
        }
    }
    with temp_module(code) as mod:
        obj = mod.Node(mod.Node()) if recursive else mod.Node(1)
        assert msgspec.json.decode(msgspec.json.encode(obj), type=mod.Node) == obj
        assert msgspec.json.schema_components(
            [mod.Node], ref_template=ref_template
        ) == ((ref,), expected)
        assert msgspec.json.schema(mod.Node, ref_template=ref_template) == {
            **ref,
            "$defs": expected,
        }


def test_component_names_collide():
    s1 = """
    import msgspec
    Ex = msgspec.defstruct("Ex", [("x", int), ("y", int)])
    """

    s2 = """
    import msgspec
    Ex = msgspec.defstruct("Ex", [("a", str), ("b", str)])
    """

    with temp_module(s1) as m1, temp_module(s2) as m2:
        (r1, r2), components = msgspec.json.schema_components([m1.Ex, m2.Ex])

    assert r1 == {"$ref": f"#/$defs/{m1.__name__}.Ex"}
    assert r2 == {"$ref": f"#/$defs/{m2.__name__}.Ex"}
    assert components == {
        f"{m1.__name__}.Ex": {
            "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
            "required": ["x", "y"],
            "title": "Ex",
            "type": "object",
        },
        f"{m2.__name__}.Ex": {
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "required": ["a", "b"],
            "title": "Ex",
            "type": "object",
        },
    }


@pytest.mark.parametrize("ref_template", ["#/$defs/{name}", "#/components/{name}"])
@pytest.mark.parametrize("reverse", [False, True])
def test_component_names_collide_in_same_module(ref_template, reverse):
    first = msgspec.defstruct("Response", [("value", int)])
    second = msgspec.defstruct("Response", [("value", str)])
    third = msgspec.defstruct("Response", [("value", bool)])
    cases = [(first, 1, "integer"), (second, "ok", "string"), (third, True, "boolean")]
    if reverse:
        cases.reverse()
    types = [case[0] for case in cases]
    schemas, components = msgspec.json.schema_components(
        types, ref_template=ref_template
    )
    assert len(components) == 3
    assert len({schema["$ref"] for schema in schemas}) == 3
    for (cls, value, expected_type), schema in zip(cases, schemas):
        encoded = msgspec.json.encode(cls(value))
        assert msgspec.json.decode(encoded, type=cls) == cls(value)
        name = schema["$ref"].rsplit("/", 1)[1]
        assert components[name]["properties"]["value"] == {"type": expected_type}
    assert msgspec.json.schema_components(types, ref_template=ref_template) == (
        schemas,
        components,
    )


def test_component_names_collide_with_reserved_suffix():
    first = msgspec.defstruct("Response", [("value", int)])
    second = msgspec.defstruct("Response", [("value", str)])
    # A normal class in the same module already needs the generated suffix.
    third = msgspec.defstruct("Response_2", [("value", bool)])
    fourth = msgspec.defstruct("Response_2", [("value", float)])
    types = [first, second, third, fourth]
    schemas, components = msgspec.json.schema_components(types)
    assert len(components) == 4
    assert len({schema["$ref"] for schema in schemas}) == 4
    for schema, expected in zip(schemas, ["integer", "string", "boolean", "number"]):
        name = schema["$ref"].rsplit("/", 1)[1]
        assert components[name]["properties"]["value"] == {"type": expected}
    assert schemas[2]["$ref"] == f"#/$defs/{third.__module__}.Response_2"


def test_component_names_collide_recursive_union():
    source = """
    import msgspec
    ResponseA = msgspec.defstruct(
        "Response", [("value", int), ("child", "ResponseA | None", None)], tag="a"
    )
    ResponseB = msgspec.defstruct(
        "Response", [("value", str), ("child", "ResponseB | None", None)], tag="b"
    )
    """
    with temp_module(source) as mod:
        typ = mod.ResponseA | mod.ResponseB
        schema = msgspec.json.schema(typ)
        refs = [item["$ref"] for item in schema["anyOf"]]
        assert len(set(refs)) == 2
        assert len(schema["$defs"]) == 2
        for cls, tag, value, ref in zip(
            [mod.ResponseA, mod.ResponseB], ["a", "b"], [1, "ok"], refs
        ):
            obj = cls(value, cls(value))
            assert msgspec.json.decode(msgspec.json.encode(obj), type=typ) == obj
            component = schema["$defs"][ref.rsplit("/", 1)[1]]
            assert component["properties"]["type"] == {"enum": [tag]}
            assert component["properties"]["child"]["anyOf"] == [
                {"$ref": ref},
                {"type": "null"},
            ]
            assert schema["discriminator"]["mapping"][tag] == ref


def test_schema_components_collects_subtypes():
    class ExEnum(enum.Enum):
        A = 1

    class ExStruct(msgspec.Struct):
        b: set[frozenset[ExEnum]] | int

    class ExDict(TypedDict):
        c: tuple[ExStruct, ...]

    class ExTuple(NamedTuple):
        d: list[ExDict]

    @dataclass
    class ExDataclass:
        e: list[ExTuple]

    (s,), components = msgspec.json.schema_components([dict[str, ExDataclass]])

    r1 = {"$ref": "#/$defs/ExEnum"}
    r2 = {"$ref": "#/$defs/ExStruct"}
    r3 = {"$ref": "#/$defs/ExDict"}
    r4 = {"$ref": "#/$defs/ExTuple"}
    r5 = {"$ref": "#/$defs/ExDataclass"}

    assert s == {"type": "object", "additionalProperties": r5}
    assert components == {
        "ExEnum": {"enum": [1], "title": "ExEnum"},
        "ExStruct": {
            "type": "object",
            "title": "ExStruct",
            "properties": {
                "b": {
                    "anyOf": [
                        {
                            "items": {
                                "items": r1,
                                "type": "array",
                                "uniqueItems": True,
                            },
                            "type": "array",
                            "uniqueItems": True,
                        },
                        {"type": "integer"},
                    ]
                }
            },
            "required": ["b"],
        },
        "ExDict": {
            "title": "ExDict",
            "type": "object",
            "properties": {"c": {"items": r2, "type": "array"}},
            "required": ["c"],
        },
        "ExTuple": {
            "title": "ExTuple",
            "type": "array",
            "prefixItems": [{"items": r3, "type": "array"}],
            "maxItems": 1,
            "minItems": 1,
        },
        "ExDataclass": {
            "title": "ExDataclass",
            "type": "object",
            "properties": {"e": {"items": r4, "type": "array"}},
            "required": ["e"],
        },
    }


def test_ref_template():
    class Ex1(msgspec.Struct):
        a: int

    class Ex2(msgspec.Struct):
        b: Ex1

    (s1, s2), components = msgspec.json.schema_components(
        [Ex1, Ex2], ref_template="#/definitions/{name}"
    )

    assert s1 == {"$ref": "#/definitions/Ex1"}
    assert s2 == {"$ref": "#/definitions/Ex2"}

    assert components == {
        "Ex1": {
            "title": "Ex1",
            "type": "object",
            "properties": {"a": {"type": "integer"}},
            "required": ["a"],
        },
        "Ex2": {
            "title": "Ex2",
            "type": "object",
            "properties": {"b": s1},
            "required": ["b"],
        },
    }


def test_multiline_docstring():
    class Example(msgspec.Struct):
        """
            indented first line

        last line.
        """

        pass

    assert msgspec.json.schema(Example) == {
        "$ref": "#/$defs/Example",
        "$defs": {
            "Example": {
                "description": "    indented first line\n\nlast line.",
                "title": "Example",
                "type": "object",
                "properties": {},
                "required": [],
            }
        },
    }


def test_multiline_docstring_summary_on_first_line():
    class Example(msgspec.Struct):
        pass

    # A docstring as Python 3.12 and older store it: the compiler keeps the
    # indentation of every line but the first
    Example.__doc__ = "Summary line.\n\n    More **details**.\n    "

    assert msgspec.json.schema(Example)["$defs"]["Example"]["description"] == (
        "Summary line.\n\nMore **details**."
    )


@pytest.mark.parametrize(
    "doc, expected",
    [
        # Only whitespace: no description
        ("   \n    ", None),
        # Closing quotes indented deeper than the text
        ("Summary.\n\nMore.\n  ", "Summary.\n\nMore."),
        # A continuation line at column 0
        ("Summary.\nNot indented.\n    ", "Summary.\nNot indented."),
        ("Summary.\n\n\tMore\ttext.\n\t", "Summary.\n\nMore    text."),
    ],
)
def test_docstring_trailing_whitespace_only_line(doc, expected):
    class Example(msgspec.Struct):
        pass

    Example.__doc__ = doc

    out = msgspec.json.schema(Example)["$defs"]["Example"]
    assert out.get("description") == expected


def test_docstring_nonstandard_indentation():
    import inspect

    class Example(msgspec.Struct):
        pass

    Example.__doc__ = "\u00a0Summary.\n\n  \u2003More details.\n"
    expected = inspect.cleandoc(textwrap.dedent(Example.__doc__))
    assert msgspec.json.schema(Example)["$defs"]["Example"]["description"] == expected


@pytest.mark.skipif(
    not getattr(subprocess, "_can_fork_exec", True),
    reason="subprocess support required",
)
def test_docstring_schema_does_not_import_inspect():
    script = textwrap.dedent(
        r"""
        import importlib.util
        import os
        import sys

        assert "inspect" not in sys.modules
        spec = importlib.util.spec_from_file_location(
            "msgspec", sys.argv[1],
            submodule_search_locations=[os.path.dirname(sys.argv[1])],
        )
        msgspec = importlib.util.module_from_spec(spec)
        sys.modules["msgspec"] = msgspec
        spec.loader.exec_module(msgspec)
        assert "inspect" not in sys.modules

        class Example(msgspec.Struct):
            x: int

        for doc, expected in [
            ("Summary.\n\n\tMore.\n", "Summary.\n\nMore."),
            ("Summary.\n\n    More\u00a0details: \u2603.", "Summary.\n\nMore\u00a0details: \u2603."),
        ]:
            Example.__doc__ = doc
            assert msgspec.json.schema(Example)["$defs"]["Example"]["description"] == expected
        assert "inspect" not in sys.modules
        """
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script, msgspec.__file__],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
