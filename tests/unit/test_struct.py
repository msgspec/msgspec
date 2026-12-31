import copy
import datetime
import enum
import gc
import operator
import pickle
import sys
import textwrap
import weakref
from contextlib import contextmanager
from inspect import Parameter, Signature
from types import SimpleNamespace
from typing import Any, Generic, TypeVar

import pytest

import msgspec
from msgspec import NODEFAULT, UNSET, Struct, defstruct, field
from msgspec.structs import StructConfig

from .utils import temp_module

if hasattr(copy, "replace"):
    # Added in Python 3.13
    copy_replace = copy.replace
else:

    def copy_replace(s, **changes):
        return s.__replace__(**changes)


@contextmanager
def nogc():
    """Temporarily disable GC"""
    try:
        gc.disable()
        yield
    finally:
        gc.enable()


class Fruit(enum.IntEnum):
    APPLE = 1
    BANANA = 2


def as_tuple(x):
    return tuple(getattr(x, f) for f in x.__struct_fields__)


@pytest.mark.parametrize("obj, str_obj", [(UNSET, "UNSET"), (NODEFAULT, "NODEFAULT")])
@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_singletons(obj, str_obj, protocol):
    assert str(obj) == str_obj
    assert pickle.loads(pickle.dumps(obj, protocol=protocol)) is obj

    cls = type(obj)
    assert cls() is obj
    with pytest.raises(TypeError):
        cls(1)
    with pytest.raises(TypeError):
        cls(foo=1)
    if obj is UNSET:
        assert bool(obj) is False
    else:
        assert bool(obj) is True


def test_field():
    f1 = msgspec.field()
    assert f1.default is NODEFAULT
    assert f1.default_factory is NODEFAULT
    assert f1.name is None

    f2 = msgspec.field(default=1)
    assert f2.default == 1
    assert f2.default_factory is NODEFAULT
    assert f2.name is None

    f3 = msgspec.field(default_factory=int)
    assert f3.default is NODEFAULT
    assert f3.default_factory is int
    assert f3.name is None

    f4 = msgspec.field(name="foo")
    assert f4.name == "foo"

    f5 = msgspec.field(name=None)
    assert f5.name is None

    with pytest.raises(TypeError, match="Cannot set both"):
        msgspec.field(default=1, default_factory=int)

    with pytest.raises(TypeError, match="must be callable"):
        msgspec.field(default_factory=1)

    with pytest.raises(TypeError, match="must be a str or None"):
        msgspec.field(name=b"bad")


def test_struct_class_attributes():
    assert Struct.__struct_fields__ == ()
    assert Struct.__struct_encode_fields__ == ()
    assert Struct.__struct_defaults__ == ()
    assert Struct.__match_args__ == ()
    assert Struct.__slots__ == ()
    assert Struct.__module__ == "msgspec"
    assert isinstance(Struct.__struct_config__, StructConfig)


def test_struct_class_and_instance_dir():
    expected = {"__struct_fields__", "__struct_config__"}
    assert expected.issubset(dir(Struct))
    assert expected.issubset(dir(Struct()))


def test_struct_instance_attributes():
    class Test(Struct):
        c: int
        b: float
        a: str = "hello"

    x = Test(1, 2.0, a="goodbye")

    assert x.__struct_fields__ == ("c", "b", "a")
    assert x.__struct_encode_fields__ == ("c", "b", "a")
    assert x.__struct_fields__ is x.__struct_encode_fields__
    assert x.__struct_defaults__ == ("hello",)
    assert x.__slots__ == ("a", "b", "c")
    assert isinstance(x.__struct_config__, StructConfig)

    assert x.c == 1
    assert x.b == 2.0
    assert x.a == "goodbye"


def test_struct_subclass_forbids_init_new_slots():
    with pytest.raises(TypeError, match="__init__"):

        class Test1(Struct):
            a: int

            def __init__(self, a):
                pass

    with pytest.raises(TypeError, match="__new__"):

        class Test2(Struct):
            a: int

            def __new__(self, a):
                pass

    with pytest.raises(TypeError, match="__slots__"):

        class Test3(Struct):
            __slots__ = ("a",)
            a: int


def test_struct_subclass_forbidden_field_names():
    with pytest.raises(
        TypeError, match="Cannot have a struct field named '__weakref__'"
    ):

        class Test1(Struct):
            __weakref__: int

    with pytest.raises(TypeError, match="Cannot have a struct field named '__dict__'"):

        class Test2(Struct):
            __dict__: int

    with pytest.raises(
        TypeError, match="Cannot have a struct field named '__msgspec_cached_hash__'"
    ):

        class Test3(Struct):
            __msgspec_cached_hash__: int


class TestMixins:
    def test_mixin_no_slots(self):
        class Mixin:
            def method(self):
                pass

        class Test1(Struct, Mixin):
            pass

        assert issubclass(Test1, Mixin)
        assert Test1.__dictoffset__ != 0
        assert Test1.__weakrefoffset__ != 0

        class Test2(Struct, Mixin, dict=True, weakref=True):
            pass

        assert Test2.__dictoffset__ != 0
        assert Test2.__weakrefoffset__ != 0

    def test_mixin_slots(self):
        class Mixin:
            __slots__ = ()

            def method(self):
                pass

        class Test1(Struct, Mixin):
            pass

        assert issubclass(Test1, Mixin)
        assert Test1.__dictoffset__ == 0
        assert Test1.__weakrefoffset__ == 0

        class Test2(Struct, Mixin, dict=True, weakref=True):
            pass

        assert Test2.__dictoffset__ != 0
        assert Test2.__weakrefoffset__ != 0

    def test_mixin_nonempty_slots(self):
        class Mixin:
            __slots__ = "_state"

            def method(self):
                try:
                    return self._state
                except AttributeError:
                    self._state = self.x + 1
                    return self._state

        class Test(Struct, Mixin):
            x: int

        assert Test.__dictoffset__ == 0

        t = Test(1)
        assert t.method() == 2
        assert t.method() == 2

    def test_mixin_forbids_init(self):
        class Mixin:
            def __init__(self):
                pass

        with pytest.raises(TypeError, match="cannot define __init__"):

            class Test(Struct, Mixin):
                pass

    def test_mixin_forbids_new(self):
        class Mixin:
            def __new__(self):
                pass

        with pytest.raises(TypeError, match="cannot define __new__"):

            class Test(Struct, Mixin):
                pass

    def test_mixin_builtin_type_errors(self):
        with pytest.raises(TypeError):

            class Test(Struct, Exception):
                pass


def test_struct_subclass_forbids_non_types():
    # Currently this failcase is handled by CPython's internals, but it's good
    # to make sure this user error actually errors.
    class Foo:
        pass

    with pytest.raises(TypeError):

        class Test(msgspec.Struct, Foo()):
            pass


def test_struct_subclass_forbids_mixed_layouts():
    class A(Struct):
        a: int
        b: int

    class B(Struct):
        c: int
        d: int

    # This error is raised by cpython
    with pytest.raises(TypeError, match="lay-out conflict"):

        class C(A, B):
            pass


def test_struct_errors_nicely_if_used_in_init_subclass():
    ran = False

    class Test(Struct):
        def __init_subclass__(cls):
            # Class attributes aren't yet defined, error nicely
            for attr in [
                "__struct_fields__",
                "__struct_encode_fields__",
                "__match_args__",
                "__struct_defaults__",
            ]:
                with pytest.raises(AttributeError):
                    getattr(cls, attr)

            # Init doesn't work
            with pytest.raises(Exception):
                cls()

            # Decoder/decode doesn't work
            for proto in [msgspec.json, msgspec.msgpack]:
                with pytest.raises(ValueError, match="isn't fully defined"):
                    proto.Decoder(cls)

                with pytest.raises(ValueError, match="isn't fully defined"):
                    proto.decode(b"", type=cls)

            nonlocal ran
            ran = True

    class Subclass(Test):
        x: int

    assert ran


class TestStructParameterOrdering:
    """Tests for parsing parameter types & defaults from one or more class
    definitions."""

    def test_no_args(self):
        class Test(Struct):
            pass

        assert Test.__struct_fields__ == ()
        assert Test.__struct_defaults__ == ()
        assert Test.__match_args__ == ()
        assert Test.__slots__ == ()

    def test_all_positional(self):
        class Test(Struct):
            y: float
            x: int

        assert Test.__struct_fields__ == ("y", "x")
        assert Test.__struct_defaults__ == ()
        assert Test.__match_args__ == ("y", "x")
        assert Test.__slots__ == ("x", "y")

    def test_all_positional_with_defaults(self):
        class Test(Struct):
            y: int = 1
            x: float = 2.0

        assert Test.__struct_fields__ == ("y", "x")
        assert Test.__struct_defaults__ == (1, 2.0)
        assert Test.__match_args__ == ("y", "x")
        assert Test.__slots__ == ("x", "y")

    def test_subclass_no_change(self):
        class Test(Struct):
            y: float
            x: int

        class Test2(Test):
            pass

        assert Test2.__struct_fields__ == ("y", "x")
        assert Test2.__struct_defaults__ == ()
        assert Test2.__match_args__ == ("y", "x")
        assert Test2.__slots__ == ()

    def test_subclass_extends(self):
        class Test(Struct):
            c: int
            b: float
            d: int = 1
            a: float = 2.0

        class Test2(Test):
            e: str = "3.0"
            f: float = 4.0

        assert Test2.__struct_fields__ == ("c", "b", "d", "a", "e", "f")
        assert Test2.__struct_defaults__ == (1, 2.0, "3.0", 4.0)
        assert Test2.__match_args__ == ("c", "b", "d", "a", "e", "f")
        assert Test2.__slots__ == ("e", "f")

    def test_subclass_overrides(self):
        class Test(Struct):
            c: int
            b: int
            d: int = 1
            a: float = 2.0

        class Test2(Test):
            b: float = 3  # switch to keyword, change type
            d: int = 4  # change default
            e: float = 5.0  # new

        assert Test2.__struct_fields__ == ("c", "b", "d", "a", "e")
        assert Test2.__struct_defaults__ == (3, 4, 2.0, 5.0)
        assert Test2.__match_args__ == ("c", "b", "d", "a", "e")
        assert Test2.__slots__ == ("e",)

    def test_subclass_with_mixin(self):
        class A(Struct):
            b: int
            a: float = 1.0

        class Mixin(Struct):
            pass

        class B(A, Mixin):
            a: float = 2.0

        assert B.__struct_fields__ == ("b", "a")
        assert B.__struct_defaults__ == (2.0,)
        assert B.__match_args__ == ("b", "a")
        assert B.__slots__ == ()

    def test_positional_after_keyword_errors(self):
        with pytest.raises(TypeError) as rec:

            class Test(Struct):
                a: int
                b: int = 1
                c: float

        assert "Required field 'c' cannot follow optional fields" in str(rec.value)

    def test_positional_after_keyword_subclass_errors(self):
        class Base(Struct):
            a: int
            b: int = 1

        with pytest.raises(TypeError) as rec:

            class Test(Base):
                c: float

        assert "Required field 'c' cannot follow optional fields" in str(rec.value)

    def test_kw_only_positional(self):
        class Test(Struct, kw_only=True):
            b: int
            a: int

        assert Test.__struct_fields__ == ("b", "a")
        assert Test.__struct_defaults__ == ()
        assert Test.__match_args__ == ()
        assert Test.__slots__ == ("a", "b")

    def test_kw_only_mixed(self):
        class Test(Struct, kw_only=True):
            b: int
            a: int = 0
            c: int
            d: int = 1

        assert Test.__struct_fields__ == ("b", "a", "c", "d")
        assert Test.__struct_defaults__ == (0, NODEFAULT, 1)
        assert Test.__match_args__ == ()
        assert Test.__slots__ == ("a", "b", "c", "d")

    def test_kw_only_positional_base_class(self):
        class Base(Struct, kw_only=True):
            b: int
            a: int

        class S1(Base):
            d: int
            c: int

        class S2(Base):
            d: int
            c: int = 1

        assert S1.__struct_fields__ == ("d", "c", "b", "a")
        assert S1.__struct_defaults__ == ()
        assert S1.__match_args__ == ("d", "c")
        assert S1.__slots__ == ("c", "d")

        assert S2.__struct_fields__ == ("d", "c", "b", "a")
        assert S2.__struct_defaults__ == (1, NODEFAULT, NODEFAULT)
        assert S2.__match_args__ == ("d", "c")
        assert S2.__slots__ == ("c", "d")

    def test_kw_only_base_class(self):
        class Base(Struct, kw_only=True):
            b: int = 1
            a: int

        class S1(Base):
            d: int
            c: int = 2

        assert S1.__struct_fields__ == ("d", "c", "b", "a")
        assert S1.__struct_defaults__ == (2, 1, NODEFAULT)
        assert S1.__match_args__ == ("d", "c")
        assert S1.__slots__ == ("c", "d")

    def test_kw_only_subclass(self):
        class Base(Struct):
            b: int
            a: int

        class S1(Base, kw_only=True):
            d: int
            c: int

        assert S1.__struct_fields__ == ("b", "a", "d", "c")
        assert S1.__struct_defaults__ == ()
        assert S1.__match_args__ == ("b", "a")
        assert S1.__slots__ == ("c", "d")

    def test_kw_only_defaults_subclass(self):
        class Base(Struct):
            b: int
            a: int = 0

        class S1(Base, kw_only=True):
            d: int
            c: int = 1

        assert S1.__struct_fields__ == ("b", "a", "d", "c")
        assert S1.__struct_defaults__ == (0, NODEFAULT, 1)
        assert S1.__match_args__ == ("b", "a")
        assert S1.__slots__ == ("c", "d")

    def test_kw_only_overrides(self):
        class Base(Struct):
            b: int
            a: int = 2

        class S1(Base, kw_only=True):
            b: int
            c: int = 3

        assert S1.__struct_fields__ == ("a", "b", "c")
        assert S1.__struct_defaults__ == (2, NODEFAULT, 3)
        assert S1.__match_args__ == ("a",)
        assert S1.__slots__ == ("c",)

    def test_kw_only_overridden(self):
        class Base(Struct, kw_only=True):
            b: int
            a: int = 2

        class S1(Base):
            b: int
            c: int = 3

        assert S1.__struct_fields__ == ("b", "c", "a")
        assert S1.__struct_defaults__ == (3, 2)
        assert S1.__match_args__ == ("b", "c")
        assert S1.__slots__ == ("c",)


class TestStructInit:
    def test_init_positional(self):
        class Test(Struct):
            a: int
            b: float
            c: int = 3
            d: float = 4.0

        assert as_tuple(Test(1, 2.0)) == (1, 2.0, 3, 4.0)
        assert as_tuple(Test(1, b=2.0)) == (1, 2.0, 3, 4.0)
        assert as_tuple(Test(a=1, b=2.0)) == (1, 2.0, 3, 4.0)
        assert as_tuple(Test(1, b=2.0, c=5)) == (1, 2.0, 5, 4.0)
        assert as_tuple(Test(1, b=2.0, d=5.0)) == (1, 2.0, 3, 5.0)
        assert as_tuple(Test(1, 2.0, 5)) == (1, 2.0, 5, 4.0)
        assert as_tuple(Test(1, 2.0, 5, 6.0)) == (1, 2.0, 5, 6.0)

        with pytest.raises(TypeError, match="Missing required argument 'a'"):
            Test()

        with pytest.raises(TypeError, match="Missing required argument 'b'"):
            Test(1)

        with pytest.raises(TypeError, match="Extra positional arguments provided"):
            Test(1, 2, 3, 4, 5)

        with pytest.raises(TypeError, match="Argument 'a' given by name and position"):
            Test(1, 2, a=3)

        with pytest.raises(TypeError, match="Unexpected keyword argument 'e'"):
            Test(1, 2, e=5)

    def test_init_kw_only(self):
        class Test(Struct, kw_only=True):
            a: int
            b: float = 2.0
            c: int = 3

        assert as_tuple(Test(a=1)) == (1, 2.0, 3)
        assert as_tuple(Test(a=1, b=4.0)) == (1, 4.0, 3)
        assert as_tuple(Test(a=1, c=4)) == (1, 2.0, 4)
        assert as_tuple(Test(a=1, b=4.0, c=5)) == (1, 4.0, 5)

        with pytest.raises(TypeError, match="Missing required argument 'a'"):
            Test()

        with pytest.raises(TypeError, match="Extra positional arguments provided"):
            Test(1)

        with pytest.raises(TypeError, match="Unexpected keyword argument 'e'"):
            Test(a=1, e=5)

    def test_init_kw_only_mixed(self):
        class Base(Struct, kw_only=True):
            c: int = 3
            d: float = 4.0

        class Test(Base):
            a: int
            b: float = 2.0

        assert as_tuple(Test(1)) == (1, 2.0, 3, 4.0)
        assert as_tuple(Test(1, 5.0)) == (1, 5.0, 3, 4.0)
        assert as_tuple(Test(a=1)) == (1, 2.0, 3, 4.0)
        assert as_tuple(Test(a=1, b=5.0)) == (1, 5.0, 3, 4.0)
        assert as_tuple(Test(1, c=5)) == (1, 2.0, 5, 4.0)

        with pytest.raises(TypeError, match="Missing required argument 'a'"):
            Test()

        with pytest.raises(TypeError, match="Argument 'a' given by name and position"):
            Test(1, b=3.0, c=4, a=3)

        with pytest.raises(TypeError, match="Extra positional arguments provided"):
            Test(1, 5.0, 3)

        with pytest.raises(TypeError, match="Unexpected keyword argument 'e'"):
            Test(1, e=5)


class TestSignature:
    def test_signature_no_args(self):
        class Test(Struct):
            pass

        sig = Signature(parameters=[])
        assert Test.__signature__ == sig

    def test_signature_positional(self):
        class Test(Struct):
            b: float
            a: int = 1

        sig = Signature(
            parameters=[
                Parameter("b", Parameter.POSITIONAL_OR_KEYWORD, annotation=float),
                Parameter(
                    "a",
                    Parameter.POSITIONAL_OR_KEYWORD,
                    default=1,
                    annotation=int,
                ),
            ]
        )
        assert Test.__signature__ == sig

    def test_signature_kw_only(self):
        class Base(Struct, kw_only=True):
            c: float
            d: int = 2

        class Test(Base):
            b: float
            a: int = 1

        sig = Signature(
            parameters=[
                Parameter("b", Parameter.POSITIONAL_OR_KEYWORD, annotation=float),
                Parameter(
                    "a",
                    Parameter.POSITIONAL_OR_KEYWORD,
                    default=1,
                    annotation=int,
                ),
                Parameter("c", Parameter.KEYWORD_ONLY, annotation=float),
                Parameter("d", Parameter.KEYWORD_ONLY, default=2, annotation=int),
            ]
        )
        assert Test.__signature__ == sig


class TestRepr:
    def test_repr_base(self):
        x = Struct()
        assert repr(x) == "Struct()"
        assert x.__rich_repr__() == []

    def test_repr_empty(self):
        class Test(Struct):
            pass

        x = Test()
        assert repr(x) == "Test()"
        assert x.__rich_repr__() == []

    def test_repr_one_field(self):
        class Test(Struct):
            a: int

        x = Test(1)
        assert repr(x) == "Test(a=1)"
        assert x.__rich_repr__() == [("a", 1)]

    def test_repr_two_fields(self):
        class Test(Struct):
            a: int
            b: str

        x = Test(1, "y")
        assert repr(x) == "Test(a=1, b='y')"
        assert x.__rich_repr__() == [("a", 1), ("b", "y")]

    def test_repr_omit_defaults_empty(self):
        class Test(Struct, repr_omit_defaults=True):
            pass

        x = Test()
        assert repr(x) == "Test()"
        assert x.__rich_repr__() == []

    def test_repr_omit_defaults_one_field(self):
        class Test(Struct, repr_omit_defaults=True):
            a: int = 0

        x = Test(0)
        assert repr(x) == "Test()"
        assert x.__rich_repr__() == []

        x = Test(1)
        assert repr(x) == "Test(a=1)"
        assert x.__rich_repr__() == [("a", 1)]

    def test_repr_omit_defaults_multiple_fields(self):
        class Test(Struct, repr_omit_defaults=True):
            a: int
            b: int = 0
            c: str = ""

        x = Test(0)
        assert repr(x) == "Test(a=0)"
        assert x.__rich_repr__() == [("a", 0)]

        x = Test(0, b=1)
        assert repr(x) == "Test(a=0, b=1)"
        assert x.__rich_repr__() == [("a", 0), ("b", 1)]

        x = Test(0, c="two")
        assert repr(x) == "Test(a=0, c='two')"
        assert x.__rich_repr__() == [("a", 0), ("c", "two")]

        x = Test(0, b=1, c="two")
        assert repr(x) == "Test(a=0, b=1, c='two')"
        assert x.__rich_repr__() == [("a", 0), ("b", 1), ("c", "two")]

    def test_repr_recursive(self):
        class Test(Struct):
            a: int
            b: Any

        t = Test(1, Test(2, None))
        t.b.b = t
        assert repr(t) == "Test(a=1, b=Test(a=2, b=...))"

    def test_repr_missing_attr_errors(self):
        class Test(Struct):
            a: int
            b: str

        t = Test(1, "hello")
        del t.b

        with pytest.raises(AttributeError):
            repr(t)

        with pytest.raises(AttributeError):
            t.__rich_repr__()

    def test_repr_errors(self):
        msg = "Oh no!"

        class Bad:
            def __repr__(self):
                raise ValueError(msg)

        class Test(Struct):
            a: object
            b: object

        t = Test(1, Bad())

        with pytest.raises(ValueError, match=msg):
            repr(t)

    def test_repr_null_deref(self):
        class A(msgspec.Struct, repr_omit_defaults=True):
            x: list[int] = []

        a = A()
        del a.x

        # must not crash:
        with pytest.raises(AttributeError, match="'x' is unset"):
            a.__rich_repr__()


def test_struct_copy():
    x = copy.copy(Struct())
    assert type(x) is Struct

    class Test(Struct):
        b: int
        a: int

    x = copy.copy(Test(1, 2))
    assert type(x) is Test
    assert x.b == 1
    assert x.a == 2


class FrozenPoint(Struct, frozen=True):
    x: int
    y: int


@pytest.mark.parametrize(
    "default",
    [
        None,
        False,
        True,
        1,
        2.0,
        1.5 + 2.32j,
        b"test",
        "test",
        (),
        frozenset(),
        frozenset((1, (2, 3, 4), 5)),
        Fruit.APPLE,
        datetime.time(1),
        datetime.date.today(),
        datetime.timedelta(seconds=2),
        datetime.datetime.now(),
        FrozenPoint(1, 2),
    ],
)
def test_struct_immutable_defaults_use_instance(default):
    class Test(Struct):
        value: object = default

    t = Test()
    assert t.value is default


@pytest.mark.parametrize("default", [[], {}, set()])
def test_struct_empty_mutable_defaults_fast_copy(default):
    class Test(Struct):
        value: object = default

    t = Test()
    assert t.value == default
    assert t.value is not default


class Point(Struct):
    x: int
    y: int


class PointKWOnly(Struct, kw_only=True):
    x: int
    y: int


@pytest.mark.parametrize("default", [[], {}, set(), bytearray()])
def test_struct_empty_mutable_defaults_work(default):
    class Test(Struct):
        value: object = default

    x = Test().value
    assert x == default
    assert x is not default


@pytest.mark.parametrize(
    "default",
    [Point(1, 2), [1], {"a": "b"}, {1, 2}, bytearray(b"test")],
)
def test_struct_nonempty_mutable_defaults_error(default):
    with pytest.raises(TypeError) as rec:

        class Test(Struct):
            value: object = default

    assert "as a default value is unsafe" in str(rec.value)
    assert repr(default) in str(rec.value)


def test_struct_defaults_from_field():
    default = []

    class Test(Struct):
        req: int = field()
        x: int = field(default=1)
        y: int = field(default_factory=lambda: 2)
        z: list[int] = field(default=default)

    t = Test(100)
    assert t.req == 100
    assert t.x == 1
    assert t.y == 2
    assert t.z == []
    assert t.z is not default


def test_struct_default_factory_errors():
    def bad():
        raise ValueError("Oh no")

    class Test(Struct):
        x: int = field(default_factory=bad)

    with pytest.raises(ValueError):
        Test()


def test_struct_reference_counting():
    """Test that struct operations that access fields properly decref"""

    class Test(Struct):
        value: list

    data = [1, 2, 3]

    t = Test(data)
    assert sys.getrefcount(data) <= 3

    repr(t)
    assert sys.getrefcount(data) <= 3

    t2 = t.__copy__()
    assert sys.getrefcount(data) <= 4

    assert t == t2
    assert sys.getrefcount(data) <= 4


def test_struct_definition_does_not_leak_annotations():
    """Defining a struct type must not retain its `__annotations__` dict"""

    class Annotation:
        pass

    ref = weakref.ref(Annotation)

    cls = defstruct("Temp", [("x", Annotation)])
    del cls, Annotation
    gc.collect()

    assert ref() is None


def test_struct_definition_does_not_leak_class_body_annotations():
    """A class body must not retain the annotations built for it"""

    def define_struct_type():
        class Annotation:
            pass

        class Example(Struct):
            x: Annotation

        return weakref.ref(Annotation)

    refs = [define_struct_type() for _ in range(3)]
    gc.collect()

    assert [ref() for ref in refs] == [None, None, None]


@pytest.mark.parametrize("spelling", ["ClassVar", "typing.ClassVar"])
def test_struct_definition_does_not_leak_module_namespace(spelling):
    """A string `ClassVar` annotation must not retain the module namespace"""

    class Sentinel:
        pass

    def define_in_temp_module():
        with temp_module(
            "import typing\nfrom typing import ClassVar\nimport msgspec\n"
        ) as mod:
            sentinel = Sentinel()
            mod.__dict__["sentinel"] = sentinel
            exec(
                "from __future__ import annotations\n"
                "class Ex(msgspec.Struct):\n"
                f"    a: {spelling}[int] = 1\n"
                "    x: int = 0\n",
                mod.__dict__,
            )
            # The leak only exists while the annotations are strings
            assert mod.Ex.__annotations__["x"] == "int"
            return weakref.ref(sentinel)

    refs = [define_in_temp_module() for _ in range(3)]
    gc.collect()

    assert [ref() for ref in refs] == [None, None, None]


def test_struct_definition_does_not_leak_non_struct_base_dict():
    """Defining a struct must not retain the type dict of a non-struct base"""

    class Sentinel:
        pass

    def define_struct_type():
        sentinel = Sentinel()
        Mixin = type("Mixin", (), {"sentinel": sentinel})

        class Example(Mixin, Struct):
            x: int

        return weakref.ref(sentinel)

    refs = [define_struct_type() for _ in range(3)]
    gc.collect()

    assert [ref() for ref in refs] == [None, None, None]


def test_struct_gc_not_added_if_not_needed():
    """Structs aren't tracked by GC until/unless they reference a container type"""

    class Test(Struct):
        x: object
        y: object

    assert not gc.is_tracked(Test(1, 2))
    assert not gc.is_tracked(Test("hello", "world"))
    assert gc.is_tracked(Test([1, 2, 3], 1))
    assert gc.is_tracked(Test(1, [1, 2, 3]))
    # Tuples are all tracked on creation, but through GC passes eventually
    # become untracked if they don't contain tracked types
    untracked_tuple = (1, 2, 3)
    for i in range(5):
        gc.collect()
        if not gc.is_tracked(untracked_tuple):
            break
    else:
        assert False, "something has changed with Python's GC, investigate"
    assert not gc.is_tracked(Test(1, untracked_tuple))
    tracked_tuple = ([],)
    assert gc.is_tracked(Test(1, tracked_tuple))

    # On mutation, if a tracked objected is stored on a struct, an untracked
    # struct will become tracked
    t = Test(1, 2)
    assert not gc.is_tracked(t)
    t.x = 3
    assert not gc.is_tracked(t)
    t.x = untracked_tuple
    assert not gc.is_tracked(t)
    t.x = []
    assert gc.is_tracked(t)

    # An error in setattr doesn't change tracked status
    t = Test(1, 2)
    assert not gc.is_tracked(t)
    with pytest.raises(AttributeError):
        t.z = []
    assert not gc.is_tracked(t)


class TestStructGC:
    @pytest.mark.skipif(
        hasattr(sys.flags, "gil") and not sys.flags.gil,
        reason="object layout is different on free-threading builds",
    )
    def test_memory_layout(self):
        sizes = {}
        for has_gc in [False, True]:

            class Test(Struct, gc=has_gc):
                x: object
                y: object

            sizes[has_gc] = sys.getsizeof(Test(1, 2))

        # Currently gc=False structs are 16 bytes smaller than gc=True structs,
        # but that's a cpython implementation detail. This test is mainly to
        # check that the smaller layout is being actually used.
        assert sizes[False] < sizes[True]

    def test_init(self):
        class Test(Struct, gc=False):
            x: object
            y: object

        assert not gc.is_tracked(Test(1, 2))
        assert not gc.is_tracked(Test([1, 2, 3], 1))
        assert not gc.is_tracked(Test(1, [1, 2, 3]))

    def test_setattr(self):
        class Test(Struct, gc=False):
            x: object
            y: object

        # Tracked status doesn't change on mutation
        t = Test(1, 2)
        assert not gc.is_tracked(t)
        t.x = []
        assert not gc.is_tracked(t)

    def test_gc_false_inherit_from_gc_true(self):
        class HasGC(Struct):
            x: object

        class NoGC(HasGC, gc=False):
            y: object

        assert gc.is_tracked(HasGC([]))
        assert not gc.is_tracked(NoGC(1, 2))
        assert not gc.is_tracked(NoGC(1, []))
        x = NoGC([], 2)
        assert not gc.is_tracked(x)
        x.y = []
        assert not gc.is_tracked(x)

    def test_gc_true_inherit_from_gc_false(self):
        class NoGC(Struct, gc=False):
            y: object

        class HasGC(NoGC, gc=True):
            x: object

        assert gc.is_tracked(HasGC(1, []))
        assert gc.is_tracked(HasGC([], 1))
        x = HasGC(1, 2)
        assert not gc.is_tracked(x)
        x.x = []
        assert gc.is_tracked(x)

    @pytest.mark.parametrize("has_gc", [False, True])
    def test_struct_gc_set_on_copy(self, has_gc):
        """Copying doesn't go through the struct constructor"""

        class Test(Struct, gc=has_gc):
            x: object
            y: object

        assert not gc.is_tracked(copy.copy(Test(1, 2)))
        assert not gc.is_tracked(copy.copy(Test(1, ())))
        assert gc.is_tracked(copy.copy(Test(1, []))) == has_gc

    def test_struct_gc_false_cannot_inherit_from_non_slots_classes(self):
        class Base:
            pass

        with pytest.raises(
            ValueError,
            match="Cannot set gc=False when inheriting from non-struct types with a __dict__",
        ):

            class Test(Struct, Base, gc=False):
                pass

    def test_struct_gc_false_can_inherit_from_slots_class_mixin(self):
        class Base:
            __slots__ = ()

        class Test(Struct, Base, gc=False):
            x: int

        t = Test(1)
        assert not gc.is_tracked(t)

    @pytest.mark.parametrize("case", ["base-dict", "base-nogc", "nobase"])
    def test_struct_gc_false_forbids_dict_true(self, case):
        if case == "base-dict":

            class Base(Struct, dict=True):
                pass

            opts = {"gc": False}
        elif case == "base-nogc":

            class Base(Struct, gc=False):
                pass

            opts = {"dict": True}
        elif case == "nobase":
            Base = Struct
            opts = {"gc": False, "dict": True}

        with pytest.raises(ValueError, match="Cannot set gc=False and dict=True"):

            class Test(Base, **opts):
                pass

    @staticmethod
    def assert_gc_false_with_weakref_rejected(base, **opts):
        with pytest.raises(ValueError, match="Cannot set gc=False and weakref=True"):

            class Test(base, **opts):
                pass

    def test_struct_gc_false_forbids_weakref_true(self):
        self.assert_gc_false_with_weakref_rejected(Struct, gc=False, weakref=True)

    def test_struct_gc_false_forbids_weakref_base(self):
        class Base(Struct, weakref=True):
            pass

        self.assert_gc_false_with_weakref_rejected(Base, gc=False)

    def test_struct_gc_false_base_forbids_weakref_true(self):
        class Base(Struct, gc=False):
            pass

        self.assert_gc_false_with_weakref_rejected(Base, weakref=True)

    def test_struct_gc_false_forbids_weakref_grandparent(self):
        class Grandparent(Struct, weakref=True):
            pass

        class Base(Grandparent):
            pass

        self.assert_gc_false_with_weakref_rejected(Base, gc=False)

    def test_struct_gc_false_forbids_weakref_slot_from_mixin(self):
        class Mixin:
            __slots__ = ("__weakref__",)

        class Base(Mixin, Struct):
            pass

        self.assert_gc_false_with_weakref_rejected(Base, gc=False)

    def test_struct_gc_false_forbids_weakref_true_defstruct(self):
        with pytest.raises(ValueError, match="Cannot set gc=False and weakref=True"):
            defstruct("Test", ["x"], gc=False, weakref=True)

    def test_struct_gc_false_and_weakref_still_allowed_apart(self):
        class NoGC(Struct, gc=False):
            x: list

        class SubNoGC(NoGC, gc=False):
            y: list

        class WithWeakRef(Struct, weakref=True):
            x: list

        assert not gc.is_tracked(NoGC([1]))
        assert not gc.is_tracked(SubNoGC([1], [2]))

        obj = WithWeakRef([1])
        assert gc.is_tracked(obj)
        assert weakref.ref(obj)() is obj


class TestStructDealloc:
    @pytest.mark.parametrize("has_gc", [False, True])
    def test_struct_dealloc_decrefs_type(self, has_gc):
        class Test1(Struct, gc=has_gc):
            x: int
            y: int

        class Test2(Struct, gc=has_gc):
            x: int
            y: int

        with nogc():
            orig_1 = sys.getrefcount(Test1)
            orig_2 = sys.getrefcount(Test2)
            t = Test1(1, 2)
            assert sys.getrefcount(Test1) <= orig_1 + 1
            del t
            assert sys.getrefcount(Test1) <= orig_1
            t = Test2(1, 2)
            assert sys.getrefcount(Test1) <= orig_1
            assert sys.getrefcount(Test2) <= orig_2 + 1
            del t
            assert sys.getrefcount(Test1) <= orig_1
            assert sys.getrefcount(Test2) <= orig_2
            gc.collect()
            assert sys.getrefcount(Test1) == orig_1
            assert sys.getrefcount(Test2) == orig_2

    @pytest.mark.parametrize("has_gc", [False, True])
    def test_struct_dealloc_calls_finalizer(self, has_gc):
        for _ in range(3):
            called = False

            class Test(Struct, gc=has_gc):
                x: int
                y: int

                def __del__(self):
                    nonlocal called
                    called = True

            t = Test(1, 2)
            if hasattr(gc, "is_finalized"):
                assert not gc.is_finalized(t)
            del t

            assert called

    @pytest.mark.parametrize("has_gc", [False, True])
    def test_struct_dealloc_supports_finalizer_resurrection(self, has_gc):
        for _ in range(3):
            called = False
            new_ref = None

            class Test(Struct, gc=has_gc):
                x: int
                y: int

                def __del__(self):
                    # XXX: Python will only run `__del__` once, even if it's
                    # resurrected FOR GC TYPES ONLY. If gc=False, cpython will
                    # happily run `__del__` every time the refcount drops to 0
                    nonlocal called
                    nonlocal new_ref
                    if not called:
                        called = True
                        new_ref = self

            t = Test(1, 2)

            del t
            assert called
            assert new_ref is not None
            del new_ref

    @pytest.mark.parametrize("has_gc", [False, True])
    def test_struct_dealloc_trashcan(self, has_gc):
        N = 100
        called = set()

        class Node(Struct, gc=has_gc):
            child: "Node | None" = None

            def __del__(self):
                called.add(id(self))

        node = None
        for _ in range(N):
            node = Node(node)

        del node
        assert len(called) == N

    @pytest.mark.parametrize("has_gc", [False, True])
    def test_struct_dealloc_decrefs_fields(self, has_gc):
        class Test(Struct, gc=has_gc):
            x: Any

        x = object()
        t = Test(x)
        count = sys.getrefcount(x)
        del t
        assert sys.getrefcount(x) == count - 1

    @pytest.mark.parametrize("has_gc", [False, True])
    def test_struct_dealloc_works_with_missing_fields(self, has_gc):
        class Test(Struct, gc=has_gc):
            x: Any
            y: Any

        x = object()
        t = Test(x, None)
        del t.y
        count = sys.getrefcount(x)
        del t
        assert sys.getrefcount(x) == count - 1

    def test_struct_dealloc_dict(self):
        class Test(Struct, dict=True):
            x: int

        called = False

        class Flag:
            def __del__(self):
                nonlocal called
                called = True

        t = Test(1)
        t.flag = Flag()
        del t
        assert called

    def test_struct_dealloc_weakref(self):
        class Test(Struct, weakref=True):
            x: int

        t = Test(1)
        # smoketest dealloc weakrefable struct doesn't crash
        del t

        t = Test(1)
        ref = weakref.ref(t)
        assert ref() is not None
        del t
        assert ref() is None

    def test_struct_dealloc_in_gc_properly_handles_type_decref(self):
        def inner():
            class Box(msgspec.Struct):
                a: Any

            gc.collect()

            o = Box(None)
            o.a = o

        for _ in range(5):
            inner()
            gc.collect()


@pytest.mark.parametrize("kw_only", [False, True])
@pytest.mark.parametrize("protocol", range(pickle.HIGHEST_PROTOCOL + 1))
def test_struct_pickle(kw_only, protocol):
    cls = PointKWOnly if kw_only else Point
    a = cls(x=1, y=2)
    b = cls(x=3, y=4)

    assert pickle.loads(pickle.dumps(a, protocol=protocol)) == a
    assert pickle.loads(pickle.dumps(b, protocol=protocol)) == b

    del a.x
    with pytest.raises(AttributeError, match="Struct field 'x' is unset"):
        pickle.dumps(a, protocol=protocol)


def test_struct_handles_missing_attributes():
    """If an attribute is unset, raise an AttributeError appropriately"""

    class MyStruct(Struct):
        x: int
        y: int
        z: str = "default"

    t = MyStruct(1, 2)
    del t.y
    t2 = MyStruct(1, 2)

    match = "Struct field 'y' is unset"

    with pytest.raises(AttributeError, match=match):
        repr(t)

    with pytest.raises(AttributeError, match=match):
        copy.copy(t)

    with pytest.raises(AttributeError, match=match):
        t == t2

    with pytest.raises(AttributeError, match=match):
        t2 == t


@pytest.mark.parametrize(
    "option, default",
    [
        ("frozen", False),
        ("order", False),
        ("eq", True),
        ("repr_omit_defaults", False),
        ("array_like", False),
        ("gc", True),
        ("omit_defaults", False),
        ("forbid_unknown_fields", False),
    ],
)
def test_struct_option_precedence(option, default):
    def get(cls):
        return getattr(cls.__struct_config__, option)

    class Default(Struct):
        pass

    assert get(Default) is default

    class Enabled(Struct, **{option: True}):
        pass

    assert get(Enabled) is True

    class Disabled(Struct, **{option: False}):
        pass

    assert get(Disabled) is False

    class T(Enabled):
        pass

    assert get(T) is True

    class T(Enabled, **{option: False}):
        pass

    assert get(T) is False

    class T(Enabled, Default):
        pass

    assert get(T) is True

    class T(Default, Enabled):
        pass

    assert get(T) is True

    class T(Default, Disabled, Enabled):
        pass

    assert get(T) is False


def test_weakref_option():
    class Default(Struct):
        pass

    assert Default.__weakrefoffset__ == 0

    class Enabled(Struct, weakref=True):
        pass

    assert Enabled.__weakrefoffset__ != 0
    assert Enabled.__struct_config__.weakref

    class Disabled(Struct, weakref=False):
        pass

    assert Disabled.__weakrefoffset__ == 0
    assert not Disabled.__struct_config__.weakref

    class T(Enabled):
        pass

    assert T.__weakrefoffset__ != 0
    assert T.__struct_config__.weakref

    class T(Enabled, Default):
        pass

    assert T.__weakrefoffset__ != 0
    assert T.__struct_config__.weakref

    class T(Default, Disabled, Enabled):
        pass

    assert T.__weakrefoffset__ != 0
    assert T.__struct_config__.weakref

    with pytest.raises(ValueError, match="Cannot set `weakref=False`"):

        class T(Enabled, weakref=False):
            pass


def test_dict_option():
    class Default(Struct):
        pass

    assert Default.__dictoffset__ == 0

    class Enabled(Struct, dict=True):
        pass

    assert Enabled.__dictoffset__ != 0
    assert Enabled.__struct_config__.dict

    class Disabled(Struct, dict=False):
        pass

    assert Disabled.__dictoffset__ == 0
    assert not Disabled.__struct_config__.dict

    class T(Enabled):
        pass

    assert T.__dictoffset__ != 0
    assert T.__struct_config__.dict

    class T(Enabled, Default):
        pass

    assert T.__dictoffset__ != 0
    assert T.__struct_config__.dict

    class T(Default, Disabled, Enabled):
        pass

    assert T.__dictoffset__ != 0
    assert T.__struct_config__.dict

    with pytest.raises(ValueError, match="Cannot set `dict=False`"):

        class T(Enabled, dict=False):
            pass


def test_cache_hash_option():
    with pytest.raises(
        ValueError, match="Cannot set cache_hash=True without frozen=True"
    ):

        class Invalid(Struct, cache_hash=True):
            pass

    class Default(Struct, frozen=True):
        pass

    assert "__msgspec_cached_hash__" not in Default.__slots__
    assert not Default.__struct_config__.cache_hash

    class Enabled(Struct, cache_hash=True, frozen=True):
        pass

    assert "__msgspec_cached_hash__" in Enabled.__slots__
    assert Enabled.__struct_config__.cache_hash

    class Disabled(Struct, cache_hash=False, frozen=True):
        pass

    assert "__msgspec_cached_hash__" not in Disabled.__slots__
    assert not Disabled.__struct_config__.cache_hash

    class T(Enabled):
        pass

    assert "__msgspec_cached_hash__" not in T.__slots__
    assert T.__struct_config__.cache_hash

    class T(Enabled, Default):
        pass

    assert "__msgspec_cached_hash__" not in T.__slots__
    assert T.__struct_config__.cache_hash

    class T(Default, Disabled, Enabled):
        pass

    assert "__msgspec_cached_hash__" not in T.__slots__
    assert T.__struct_config__.cache_hash

    with pytest.raises(ValueError, match="Cannot set `cache_hash=False`"):

        class T(Enabled, cache_hash=False):
            pass


def test_invalid_option_raises():
    with pytest.raises(TypeError):

        class Foo(Struct, invalid=True):
            pass


class FrozenPoint(Struct, frozen=True):
    x: int
    y: int


class TestHash:
    def test_frozen_objects_hashable(self):
        p1 = FrozenPoint(1, 2)
        p2 = FrozenPoint(1, 2)
        p3 = FrozenPoint(1, 3)
        assert hash(p1) == hash(p2)
        assert hash(p1) != hash(p3)
        assert p1 == p2
        assert p1 != p3

    def test_frozen_objects_hash_errors_if_field_unhashable(self):
        p = FrozenPoint(1, [2])
        with pytest.raises(TypeError):
            hash(p)

    def test_frozen_hash_mutable_objects_hash_errors(self):
        p = Point(1, 2)
        with pytest.raises(TypeError, match="unhashable type"):
            hash(p)

    def test_hash_includes_type(self):
        Ex1 = defstruct("Ex1", ["x"], frozen=True)
        Ex2 = defstruct("Ex2", ["x"], frozen=True)
        Ex3 = defstruct("Ex3", [], frozen=True)
        Ex4 = defstruct("Ex4", [], frozen=True)
        assert hash(Ex1(1)) == hash(Ex1(1))
        assert hash(Ex1(1)) != hash(Ex2(1))
        assert hash(Ex3()) == hash(Ex3())
        assert hash(Ex3()) != hash(Ex4())

    def test_cache_hash(self):
        class Inner:
            def __init__(self):
                self.hash_calls = 0

            def __hash__(self):
                self.hash_calls += 1
                return 123

        class Cached(Struct, frozen=True, cache_hash=True):
            x: int
            y: Inner

        assert "__msgspec_cached_hash__" in Cached.__slots__
        obj = Cached(1, Inner())
        assert not hasattr(obj, "__msgspec_cached_hash__")
        assert hash(obj) == hash(obj)
        assert obj.__msgspec_cached_hash__ == hash(obj)
        assert obj.y.hash_calls == 1


class TestSetAttr:
    def test_frozen_objects_no_setattr(self):
        p = FrozenPoint(1, 2)
        with pytest.raises(AttributeError, match="immutable type: 'FrozenPoint'"):
            p.x = 3

    @pytest.mark.parametrize("base_gc", [True, None, False])
    @pytest.mark.parametrize("base_frozen", [True, False])
    @pytest.mark.parametrize("has_gc", [True, None, False])
    def test_override_setattr(self, has_gc, base_gc, base_frozen):
        called = False

        class Base(Struct, gc=base_gc, frozen=base_frozen):
            pass

        class Test(Struct, gc=has_gc, frozen=False):
            x: Any

            def __setattr__(self, name, value):
                nonlocal called
                called = True
                super().__setattr__(name, value)

        t = Test(1)
        assert not called
        t.x = 2
        assert called
        if has_gc:
            assert not gc.is_tracked(t)
            t.x = [1]
            assert gc.is_tracked(t)

    @pytest.mark.parametrize("base_gc", [True, None, False])
    @pytest.mark.parametrize("has_gc", [True, None, False])
    def test_override_setattr_inherit(self, base_gc, has_gc):
        called = False

        class Base(Struct, gc=base_gc):
            x: Any

            def __setattr__(self, name, value):
                nonlocal called
                called = True
                super().__setattr__(name, value)

        class Test(Base, gc=has_gc):
            pass

        t = Test(1)
        assert not called
        t.x = 2
        assert called
        if has_gc:
            assert not gc.is_tracked(t)
            t.x = [1]
            assert gc.is_tracked(t)

    def test_force_setattr(self):
        class Ex(Struct, frozen=True):
            x: Any

        obj = Ex(1)

        res = msgspec.structs.force_setattr(obj, "x", 2)
        assert res is None
        assert obj.x == 2

        with pytest.raises(AttributeError):
            msgspec.structs.force_setattr(obj, "oops", 3)

        with pytest.raises(TypeError):
            msgspec.structs.force_setattr(1, "oops", 3)

    @pytest.mark.parametrize("has_gc", [False, True])
    def test_force_setattr_gc_tracking(self, has_gc):
        Ex = defstruct("Ex", [("x", Any)], frozen=True, gc=has_gc)

        obj = Ex(1)
        msgspec.structs.force_setattr(obj, "x", 2)
        assert not gc.is_tracked(obj)
        msgspec.structs.force_setattr(obj, "x", [])
        assert gc.is_tracked(obj) == has_gc

    @pytest.mark.parametrize("frozen", [True, False])
    @pytest.mark.parametrize(
        "path",
        [
            "init",
            "json",
            "json_array_like",
            "msgpack_array_like",
            "convert_array_like",
            "convert_from_attributes",
            "replace",
        ],
    )
    def test_post_init_stored_cycle_collected(self, path, frozen):
        array_like = path.endswith("array_like")

        if frozen:

            def __post_init__(self):
                msgspec.structs.force_setattr(self, "x", [self])

        else:

            def __post_init__(self):
                self.x = [self]

        Ex = defstruct(
            "Ex",
            [("x", Any, None)],
            frozen=frozen,
            weakref=True,
            array_like=array_like,
            namespace={"__post_init__": __post_init__},
        )

        if path == "init":
            obj = Ex(1)
        elif path == "json":
            obj = msgspec.json.decode(b'{"x": 1}', type=Ex)
        elif path == "json_array_like":
            obj = msgspec.json.decode(b"[1]", type=Ex)
        elif path == "msgpack_array_like":
            obj = msgspec.msgpack.decode(msgspec.msgpack.encode([1]), type=Ex)
        elif path == "convert_array_like":
            obj = msgspec.convert([1], Ex)
        elif path == "convert_from_attributes":
            obj = msgspec.convert(SimpleNamespace(x=1), Ex, from_attributes=True)
        else:
            obj = msgspec.structs.replace(Ex(1), x=2)

        assert gc.is_tracked(obj)
        ref = weakref.ref(obj)
        del obj
        gc.collect()
        assert ref() is None


class TestOrderAndEq:
    @staticmethod
    def assert_eq(a, b):
        assert a == b
        assert not a != b

    @staticmethod
    def assert_neq(a, b):
        assert a != b
        assert not a == b

    def test_order_no_eq_errors(self):
        with pytest.raises(ValueError, match="Cannot set eq=False and order=True"):

            class Test(Struct, order=True, eq=False):
                pass

    def test_struct_eq_false(self):
        class Point(Struct, eq=False):
            x: int
            y: int

        p = Point(1, 2)
        # identity based equality
        self.assert_eq(p, p)
        self.assert_neq(p, Point(1, 2))
        # identity based hash
        assert hash(p) == hash(p)
        assert hash(p) != hash(Point(1, 2))

    def test_struct_eq(self):
        class Test(Struct):
            a: int
            b: int

        class Test2(Test):
            pass

        x = Struct()

        self.assert_eq(x, Struct())
        self.assert_neq(x, None)

        x = Test(1, 2)
        self.assert_eq(x, Test(1, 2))
        self.assert_neq(x, None)
        self.assert_neq(x, Test(1, 3))
        self.assert_neq(x, Test(2, 2))
        self.assert_neq(x, Test2(1, 2))

    def test_struct_override_eq(self):
        class Ex(Struct):
            a: int
            b: int

            def __eq__(self, other):
                return self.a == other.a

        x = Ex(1, 2)
        y = Ex(1, 3)
        z = Ex(2, 3)

        self.assert_eq(x, y)
        self.assert_neq(x, z)

    def test_struct_eq_identity_fastpath(self):
        class Bad:
            def __eq__(self, other):
                raise ValueError("Oh no!")

        class Test(Struct):
            a: int
            b: Bad

        t = Test(1, Bad())
        self.assert_eq(t, t)

    @pytest.mark.parametrize("op", ["le", "lt", "ge", "gt"])
    def test_struct_order(self, op):
        func = getattr(operator, op)

        class Point(Struct, order=True):
            x: int
            y: int

        origin = Point(0, 0)
        for x in [-1, 0, 1]:
            for y in [-1, 0, 1]:
                sol = func((0, 0), (x, y))
                res = func(origin, Point(x, y))
                assert res == sol

        assert func(origin, origin) == func(1, 1)

    @pytest.mark.parametrize("eq, order", [(False, False), (True, False), (True, True)])
    def test_struct_compare_returns_notimplemented(self, eq, order):
        class Test(Struct, eq=eq, order=order):
            x: int

        t1 = Test(1)
        t2 = Test(2)
        assert t1.__eq__(t2) is (False if eq else NotImplemented)
        assert t1.__lt__(t2) is (True if order else NotImplemented)
        assert t1.__eq__(None) is NotImplemented
        assert t1.__lt__(None) is NotImplemented

    @pytest.mark.parametrize("op", ["eq", "ne", "le", "lt", "ge", "gt"])
    def test_struct_compare_errors(self, op):
        func = getattr(operator, op)

        class Bad:
            def __eq__(self, other):
                raise ValueError("Oh no!")

        class Test(Struct, order=True):
            a: object
            b: object

        t = Test(1, Bad())
        t2 = Test(1, 2)

        with pytest.raises(ValueError, match="Oh no!"):
            func(t, t2)
        with pytest.raises(ValueError, match="Oh no!"):
            func(t2, t)


class TestTagAndTagField:
    @pytest.mark.parametrize(
        "opts, tag_field, tag",
        [
            # Default & explicit NULL
            ({}, None, None),
            ({"tag": None, "tag_field": None}, None, None),
            # tag=True
            ({"tag": True}, "type", "Test"),
            ({"tag": True, "tag_field": "test"}, "test", "Test"),
            # tag=False
            ({"tag": False}, None, None),
            ({"tag": False, "tag_field": "kind"}, None, None),
            # tag str
            ({"tag": "test"}, "type", "test"),
            (dict(tag="test", tag_field="kind"), "kind", "test"),
            # tag int
            ({"tag": 1}, "type", 1),
            (dict(tag=1, tag_field="kind"), "kind", 1),
            # tag callable
            (dict(tag=lambda n: n.lower()), "type", "test"),
            (dict(tag=lambda n: n.lower(), tag_field="kind"), "kind", "test"),
            # tag_field alone
            (dict(tag_field="kind"), "kind", "Test"),
        ],
    )
    def test_config(self, opts, tag_field, tag):
        class Test(Struct, **opts):
            x: int
            y: int

        assert Test.__struct_config__.tag_field == tag_field
        assert Test.__struct_config__.tag == tag

    @pytest.mark.parametrize(
        "opts1, opts2, tag_field, tag",
        [
            # tag=True
            ({"tag": True}, {}, "type", "S2"),
            ({"tag": True}, {"tag": None}, "type", "S2"),
            ({"tag": True}, {"tag": False}, None, None),
            ({"tag": True}, {"tag_field": "foo"}, "foo", "S2"),
            # tag str
            ({"tag": "test"}, {}, "type", "test"),
            ({"tag": "test"}, {"tag": "test2"}, "type", "test2"),
            ({"tag": "test"}, {"tag": None}, "type", "test"),
            ({"tag": "test"}, {"tag_field": "foo"}, "foo", "test"),
            # tag int
            ({"tag": 1}, {}, "type", 1),
            ({"tag": 1}, {"tag": "test2"}, "type", "test2"),
            ({"tag": 1}, {"tag": None}, "type", 1),
            ({"tag": 1}, {"tag_field": "foo"}, "foo", 1),
            # tag callable
            ({"tag": lambda n: n.lower()}, {}, "type", "s2"),
            ({"tag": lambda n: n.lower()}, {"tag": False}, None, None),
            ({"tag": lambda n: n.lower()}, {"tag": None}, "type", "s2"),
            ({"tag": lambda n: n.lower()}, {"tag_field": "foo"}, "foo", "s2"),
        ],
    )
    def test_inheritance(self, opts1, opts2, tag_field, tag):
        class S1(Struct, **opts1):
            pass

        class S2(S1, **opts2):
            pass

        assert S2.__struct_config__.tag_field == tag_field
        assert S2.__struct_config__.tag == tag

    def test_tag_uses_simple_qualname(self):
        class S1(Struct, tag=True):
            class S2(Struct, tag=True):
                pass

        assert S1.__struct_config__.tag == "S1"
        assert S1.S2.__struct_config__.tag == "S1.S2"

        class S1(Struct, tag=str.lower):
            class S2(Struct, tag=str.lower):
                pass

        assert S1.__struct_config__.tag == "s1"
        assert S1.S2.__struct_config__.tag == "s1.s2"

    @pytest.mark.parametrize("tag", [b"bad", lambda n: b"bad"])
    def test_tag_wrong_type(self, tag):
        with pytest.raises(TypeError, match="`tag` must be a `str` or an `int`"):

            class Test(Struct, tag=tag):
                pass

    @pytest.mark.parametrize("tag", [-(2**63) - 1, 2**63])
    def test_tag_integer_out_of_range(self, tag):
        with pytest.raises(ValueError, match="Integer `tag` values must be"):

            class Test(Struct, tag=tag):
                pass

    def test_tag_field_wrong_type(self):
        with pytest.raises(TypeError, match="`tag_field` must be a `str`"):

            class Test(Struct, tag_field=b"bad"):
                pass

    def test_tag_field_collision(self):
        with pytest.raises(ValueError, match="tag_field='y'"):

            class Test(Struct, tag_field="y"):
                x: int
                y: int

    def test_tag_field_inheritance_collision(self):
        # Inherit the tag field
        class Base(Struct, tag_field="y"):
            pass

        with pytest.raises(ValueError, match="tag_field='y'"):

            class Test(Base):
                x: int
                y: int

        # Inherit the field
        class Base(Struct):
            x: int
            y: int

        with pytest.raises(ValueError, match="tag_field='y'"):

            class Test(Base, tag_field="y"):  # noqa
                pass


class TestRename:
    def test_field_name(self):
        class Test(Struct):
            x: int = field(name="field_x")

        assert Test.__struct_encode_fields__ == ("field_x",)

    def test_rename_mixed_with_field_name(self):
        class Test(Struct, rename="upper"):
            x: int = field(name="field_x")
            y: int

        assert Test.__struct_encode_fields__ == ("field_x", "Y")

    def test_rename_no_change(self):
        class Test(Struct, rename="lower"):
            x: int

        assert Test.__struct_fields__ is Test.__struct_encode_fields__

    def test_field_name_no_change(self):
        class Test(Struct):
            x: int = field(name="x")

        assert Test.__struct_fields__ is Test.__struct_encode_fields__

    def test_field_name_none(self):
        class Test(Struct):
            x: int = field(name=None)

        assert Test.__struct_fields__ is Test.__struct_encode_fields__

        class Test(Struct, rename="upper"):
            x: int = field(name=None)

        assert Test.__struct_encode_fields__ == ("X",)

    def test_rename_explicit_none(self):
        class Test(Struct, rename=None):
            field_one: int
            field_two: str

        assert Test.__struct_encode_fields__ == ("field_one", "field_two")
        assert Test.__struct_fields__ is Test.__struct_encode_fields__

    def test_rename_lower(self):
        class Test(Struct, rename="lower"):
            field_One: int
            field_Two: str

        assert Test.__struct_encode_fields__ == ("field_one", "field_two")

    def test_rename_upper(self):
        class Test(Struct, rename="upper"):
            field_one: int
            field_two: str

        assert Test.__struct_encode_fields__ == ("FIELD_ONE", "FIELD_TWO")

    def test_rename_kebab(self):
        class Test(Struct, rename="kebab"):
            field_one: int
            field_two_with_suffix: str
            __field_three__: bool
            field4: float
            _field_five: int

        assert Test.__struct_encode_fields__ == (
            "field-one",
            "field-two-with-suffix",
            "field-three",
            "field4",
            "field-five",
        )

    def test_rename_camel(self):
        class Test(Struct, rename="camel"):
            field_one: int
            field_two_with_suffix: str
            __field__three__: bool
            field4: float
            _field_five: int

        assert Test.__struct_encode_fields__ == (
            "fieldOne",
            "fieldTwoWithSuffix",
            "__fieldThree",
            "field4",
            "_fieldFive",
        )

    def test_rename_pascal(self):
        class Test(Struct, rename="pascal"):
            field_one: int
            field_two_with_suffix: str
            __field__three__: bool
            field4: float
            _field_five: int

        assert Test.__struct_encode_fields__ == (
            "FieldOne",
            "FieldTwoWithSuffix",
            "__FieldThree",
            "Field4",
            "_FieldFive",
        )

    def test_rename_callable(self):
        class Test(Struct, rename=str.title):
            field_one: int
            field_two: str

        assert Test.__struct_encode_fields__ == ("Field_One", "Field_Two")

    def test_rename_callable_returns_none(self):
        class Test(Struct, rename={"from_": "from"}.get):
            from_: str
            to: str

        assert Test.__struct_encode_fields__ == ("from", "to")

    def test_rename_callable_returns_non_string(self):
        with pytest.raises(
            TypeError,
            match="Expected calling `rename` to return a `str` or `None`, got `int`",
        ):

            class Test(Struct, rename=lambda x: 1):
                aa1: int
                aa2: int
                ab1: int

    def test_rename_mapping(self):
        class Test(Struct, rename={"from_": "from"}):
            from_: str
            to: str

        assert Test.__struct_encode_fields__ == ("from", "to")

    def test_rename_mapping_getitem_error_propagates(self):
        class Rename:
            def __getitem__(self, key):
                if key == "a":
                    raise ZeroDivisionError("oops")
                raise KeyError(key)

        with pytest.raises(ZeroDivisionError, match="oops"):

            class Test(Struct, rename=Rename()):
                b: int
                a: int

        class Test2(Struct, rename=Rename()):
            b: int

        assert Test2.__struct_encode_fields__ == ("b",)

    def test_rename_bad_value(self):
        with pytest.raises(ValueError, match="rename='invalid' is unsupported"):

            class Test(Struct, rename="invalid"):
                x: int

    def test_rename_bad_type(self):
        with pytest.raises(TypeError, match="str, callable, or mapping"):

            class Test(Struct, rename=1):
                x: int

    def test_rename_fields_collide(self):
        with pytest.raises(ValueError, match="Multiple fields rename to the same name"):

            class Test(Struct, rename=lambda x: x[:2]):
                aa1: int
                aa2: int
                ab1: int

    @pytest.mark.parametrize("field", ["foo\\bar", 'foo"bar', "foo\tbar"])
    def test_rename_field_invalid_characters(self, field):
        with pytest.raises(ValueError) as rec:

            class Test(Struct, rename=lambda x: field):
                x: int

        assert field in str(rec.value)
        assert "must not contain" in str(rec.value)

    def test_rename_inherit(self):
        class Base(Struct, rename="upper"):
            pass

        class Test1(Base):
            x: int

        assert Test1.__struct_encode_fields__ == ("X",)

        class Test2(Base, rename="camel"):
            my_field: int

        assert Test2.__struct_encode_fields__ == ("myField",)

        class Test3(Test2, rename="kebab"):
            my_other_field: int

        assert Test3.__struct_encode_fields__ == ("myField", "my-other-field")

        class Test4(Base, rename=None):
            my_field: int

        assert Test4.__struct_encode_fields__ == ("my_field",)

    def test_field_name_override_inherited(self):
        class Base(Struct):
            x: int = field(name="_x")

        class Test1(Base):
            x: int = field(name="x")

        assert Test1.__struct_encode_fields__ == ("x",)

        class Test2(Base):
            x: int = 1

        assert Test2.__struct_encode_fields__ == ("_x",)

    def test_rename_override_inherited(self):
        class Base(Struct, rename="upper"):
            x: int

        class Test(Base, rename="lower"):
            x: int

        assert Test.__struct_encode_fields__ == ("x",)

    def test_rename_fields_only_used_for_encode_and_decode(self):
        """Check that the renamed fields don't show up elsewhere"""

        class Test(Struct, rename="upper"):
            one: int
            two: str

        t = Test(one=1, two="test")
        assert t.one == 1
        assert t.two == "test"
        assert repr(t) == "Test(one=1, two='test')"
        with pytest.raises(TypeError, match="Missing required argument 'two'"):
            Test(one=1)


class TestIntKeys:
    def test_int_keys_basic(self):
        class Test(Struct, int_keys={"a": 0, "b": 1}):
            a: int
            b: int

        assert Test.__struct_fields__ == ("a", "b")
        # int_keys does not affect the string encode fields
        assert Test.__struct_encode_fields__ == ("a", "b")

    def test_int_keys_value_out_of_range(self):
        with pytest.raises(ValueError, match=r"\[-2\*\*63, 2\*\*63 - 1\]"):

            class Test(Struct, int_keys={"a": 2**63}):
                a: int

    def test_int_keys_value_not_int(self):
        with pytest.raises(TypeError, match="int_keys"):

            class Test(Struct, int_keys={"a": "nope"}):
                a: int

    def test_int_keys_duplicate_value(self):
        with pytest.raises(ValueError, match="unique"):

            class Test(Struct, int_keys={"a": 0, "b": 0}):
                a: int
                b: int

    def test_int_keys_unknown_field(self):
        with pytest.raises(ValueError, match="does not exist"):

            class Test(Struct, int_keys={"nope": 0}):
                a: int

    def test_int_keys_negative_ok(self):
        class Test(Struct, int_keys={"a": -1}):
            a: int

        buf = msgspec.msgpack.encode(Test(5))
        assert msgspec.msgpack.decode(buf) == {-1: 5}
        assert msgspec.msgpack.decode(buf, type=Test) == Test(5)

    def test_int_keys_inheritance(self):
        class Base(Struct, int_keys={"a": 0}):
            a: int

        class Child(Base, int_keys={"b": 1}):
            b: int

        # Child merges base + own int_keys
        buf = msgspec.msgpack.encode(Child(1, 2))
        assert msgspec.msgpack.decode(buf) == {0: 1, 1: 2}
        assert msgspec.msgpack.decode(buf, type=Child) == Child(1, 2)

    def test_int_keys_inheritance_override(self):
        class Base(Struct, int_keys={"a": 0}):
            a: int

        class Child(Base, int_keys={"a": 5}):
            a: int

        buf = msgspec.msgpack.encode(Child(9))
        assert msgspec.msgpack.decode(buf) == {5: 9}

    def test_int_keys_defstruct(self):
        Test = defstruct("Test", ["a", "b"], int_keys={"a": 0, "b": 1})
        buf = msgspec.msgpack.encode(Test(1, 2))
        assert msgspec.msgpack.decode(buf) == {0: 1, 1: 2}
        assert msgspec.msgpack.decode(buf, type=Test) == Test(1, 2)

    def test_int_keys_introspection_via_fields(self):
        import msgspec.structs

        class Test(msgspec.Struct, int_keys={"a": 0, "b": 5}, rename={"c": "cee"}):
            a: int
            b: int
            c: str = "z"

        by_name = {f.name: f for f in msgspec.structs.fields(Test)}
        assert by_name["a"].int_key == 0
        assert by_name["b"].int_key == 5
        assert by_name["c"].int_key is None          # str-renamed, not int-keyed
        assert by_name["c"].encode_name == "cee"
        assert Test.__struct_encode_int_keys__ == (0, 5, None)

    def test_int_keys_introspection_absent(self):
        import msgspec.structs

        class Plain(msgspec.Struct):
            x: int

        assert Plain.__struct_encode_int_keys__ is None
        assert msgspec.structs.fields(Plain)[0].int_key is None

    def test_int_keys_array_like_rejected(self):
        # array_like drops field keys entirely, so int_keys would be a silent
        # no-op -- reject the combination at class creation instead.
        with pytest.raises(ValueError, match="array_like"):
            class P(msgspec.Struct, array_like=True, int_keys={"a": 1}):
                a: int

        with pytest.raises(ValueError, match="array_like"):
            msgspec.defstruct("Q", [("a", int)], array_like=True, int_keys={"a": 1})

    @pytest.mark.parametrize("key", [-(2**63), 2**63 - 1])
    def test_int_keys_int64_boundaries_accepted(self, key):
        class Test(Struct, int_keys={"a": key}):
            a: int

        assert Test.__struct_encode_int_keys__ == (key,)

    @pytest.mark.parametrize("key", [-(2**63) - 1, 2**63, 2**64])
    def test_int_keys_value_outside_int64_rejected(self, key):
        with pytest.raises(ValueError, match=r"\[-2\*\*63, 2\*\*63 - 1\]"):

            class Test(Struct, int_keys={"a": key}):
                a: int

    def test_int_keys_conflict_with_renamed_field(self):
        # In JSON the int key 1 is written as "1", the same key as field `b`
        with pytest.raises(ValueError, match="conflicts with field 'b'"):

            class Test(Struct, int_keys={"a": 1}, rename={"b": "1"}):
                a: int
                b: int = 0

    def test_int_keys_conflict_with_field_named_like_int(self):
        with pytest.raises(ValueError, match="conflicts with field"):
            defstruct("Test", [("a", int), ("1", int)], int_keys={"a": 1})

    def test_int_keys_conflict_with_renamed_field_via_rename_callable(self):
        with pytest.raises(ValueError, match="conflicts with field 'b'"):

            class Test(
                Struct,
                int_keys={"a": -5},
                rename=lambda n: "-5" if n == "b" else None,
            ):
                a: int
                b: int

    def test_int_keys_conflict_with_field_name_in_subclass(self):
        class Base(Struct, int_keys={"a": 1}):
            a: int

        with pytest.raises(ValueError, match="conflicts with field 'b'"):

            class Child(Base, rename={"b": "1"}):
                b: int

    def test_int_keys_same_field_name_and_key_spelling_allowed(self):
        # Both spellings name the same field, so there's no ambiguity
        class Test(Struct, int_keys={"a": 1}, rename={"a": "1"}):
            a: int

        assert Test.__struct_encode_fields__ == ("1",)
        assert Test.__struct_encode_int_keys__ == (1,)

    def test_int_keys_conflict_with_tag_field(self):
        with pytest.raises(
            ValueError, match="tag_field='1' conflicts with the `int_keys` value 1"
        ):

            class Test(Struct, tag=True, tag_field="1", int_keys={"a": 1}):
                a: int

        with pytest.raises(ValueError, match="tag_field='-2' conflicts"):
            defstruct("Test", [("a", int)], tag="t", tag_field="-2", int_keys={"a": -2})

    def test_int_keys_tag_field_conflict_inherited(self):
        class Base(Struct, tag=True, tag_field="1"):
            pass

        with pytest.raises(ValueError, match="tag_field='1' conflicts"):

            class Child(Base, int_keys={"a": 1}):
                a: int

    def test_int_keys_no_conflict_when_untagged(self):
        # `tag_field` is ignored (and so can't conflict) when `tag=False`
        class Test(Struct, tag=False, tag_field="1", int_keys={"a": 1}):
            a: int

        assert Test.__struct_config__.tag_field is None
        assert msgspec.json.encode(Test(5)) == b'{"1":5}'


class TestDefStruct:
    class PlainMeta(msgspec.StructMeta):
        pass

    class CustomMeta(msgspec.StructMeta):
        def __new__(mcls, name, bases, namespace, **kwargs):
            return super().__new__(mcls, name, bases, namespace, **kwargs)

    class CustomBase(Struct, metaclass=CustomMeta):
        pass

    def test_defstruct_simple(self):
        Point = defstruct("Point", ["x", "y"])
        assert type(Point) is msgspec.StructMeta
        assert issubclass(Point, Struct)
        assert as_tuple(Point(1, 2)) == (1, 2)
        assert Point.__module__ == "tests.unit.test_struct"

    def test_defstruct_empty(self):
        Empty = defstruct("Empty", [])
        assert as_tuple(Empty()) == ()

    def test_defstruct_fields(self):
        Test = defstruct("Point", ["x", ("y", int), ("z", int, 0)])
        assert Test.__struct_fields__ == ("x", "y", "z")
        assert Test.__struct_defaults__ == (0,)
        assert Test.__annotations__ == {"x": Any, "y": int, "z": int}
        assert as_tuple(Test(1, 2)) == (1, 2, 0)
        assert as_tuple(Test(1, 2, 3)) == (1, 2, 3)

    def test_defstruct_fields_iterable(self):
        Test = defstruct("Point", ((n, int) for n in "xyz"))
        assert Test.__struct_fields__ == ("x", "y", "z")
        assert Test.__annotations__ == {"x": int, "y": int, "z": int}

    @pytest.mark.parametrize("spelling", ["ClassVar", "typing.ClassVar"])
    @pytest.mark.parametrize("module", ["", "module=None"])
    def test_defstruct_classvar_string_annotation_without_module(
        self,
        spelling,
        module,
    ):
        source = f"""
        import typing
        from typing import ClassVar
        from msgspec import defstruct

        Ex = defstruct(
            "Ex",
            [("a", int), ("cv", "{spelling}[int]", 1)],
            {module})
        """
        with temp_module(source) as mod:
            assert mod.Ex.__module__ == mod.__name__
            assert mod.Ex.__struct_fields__ == ("a",)
            assert mod.Ex.cv == 1

    def test_defstruct_errors(self):
        with pytest.raises(TypeError, match="must be str, not int"):
            defstruct(1)

        with pytest.raises(TypeError, match="`fields` must be an iterable"):
            defstruct("Test", 1)

        with pytest.raises(TypeError, match="items in `fields` must be one of"):
            defstruct("Test", ["x", 1])

        with pytest.raises(TypeError, match="items in `fields` must be one of"):
            defstruct("Test", ["x", (1, 2)])

        with pytest.raises(TypeError, match="duplicate field name 'x'"):
            defstruct("Test", [("x", int), ("x", str)])

        with pytest.raises(TypeError, match="duplicate field name 'x'"):
            defstruct("Test", ["x", "x"])

        with pytest.raises(TypeError, match="must be a tuple or None"):
            defstruct("Test", [], bases=[])

        with pytest.raises(TypeError, match="must be a str or None"):
            defstruct("Test", [], module=1)

        with pytest.raises(TypeError, match="must be a dict or None"):
            defstruct("Test", [], namespace=1)

    @pytest.mark.parametrize("meta", [msgspec.StructMeta, PlainMeta])
    def test_defstruct_bases(self, meta):
        class Base(Struct, metaclass=meta):
            z: int

        Point = defstruct("Point", ["x", "y"], bases=(Base,))
        assert type(Point) is meta
        assert issubclass(Point, Base)
        assert Point.__struct_fields__ == ("z", "x", "y")
        assert as_tuple(Point(1, 2, 3)) == (1, 2, 3)

    def test_defstruct_custom_metaclass_int_keys(self):
        class Meta(msgspec.StructMeta):
            pass

        class Base(Struct, metaclass=Meta):
            pass

        Test = defstruct("Test", ["a", "b"], bases=(Base,), int_keys={"a": 1})
        assert type(Test) is Meta
        assert Test.__struct_encode_int_keys__ == (1, None)
        assert msgspec.msgpack.decode(
            msgspec.msgpack.encode(Test(1, 2)), type=Test
        ) == Test(1, 2)
        assert msgspec.to_builtins(Test(1, 2)) == {1: 1, "b": 2}

    def test_defstruct_custom_metaclass_hooks(self):
        calls = []

        class HookMeta(msgspec.StructMeta):
            def __new__(mcls, name, bases, namespace, **kwargs):
                calls.append(("new", name))
                kwargs.setdefault("kw_only", True)
                kwargs.setdefault("frozen", True)
                return super().__new__(mcls, name, bases, namespace, **kwargs)

            def __init__(cls, name, bases, namespace, **kwargs):
                calls.append(("init", name))
                super().__init__(name, bases, namespace, **kwargs)

        class Base(Struct, metaclass=HookMeta, frozen=False):
            z: int

        calls.clear()
        Dynamic = defstruct("Dynamic", [("x", int)], bases=(Base,))
        assert calls == [("new", "Dynamic"), ("init", "Dynamic")]

        assert Dynamic.__struct_config__.frozen is True
        assert as_tuple(Dynamic(z=1, x=2)) == (1, 2)
        with pytest.raises(TypeError, match="Extra positional arguments"):
            Dynamic(2, z=1)

        Explicit = defstruct(
            "Explicit", ["x"], bases=(Base,), kw_only=False, frozen=False
        )
        assert Explicit.__struct_config__.frozen is False
        assert Explicit(2, z=1).x == 2

    @pytest.mark.parametrize("base", [Struct, CustomBase])
    def test_defstruct_config_flag_bool_called_once(self, base):
        class Flag:
            calls = 0

            def __bool__(self):
                self.calls += 1
                return self.calls == 1

        flag = Flag()
        Dynamic = defstruct("Dynamic", [], bases=(base,), frozen=flag)
        assert flag.calls == 1
        assert Dynamic.__struct_config__.frozen is True

    def test_defstruct_config_flag_bool_error(self):
        class Flag:
            def __bool__(self):
                raise ValueError("invalid flag")

        with pytest.raises(ValueError, match="invalid flag"):
            defstruct("Dynamic", [], kw_only=Flag())

    def test_defstruct_bases_none(self):
        Point = defstruct("Point", ["x", "y"], bases=None)
        assert Point.mro() == [Point, *Struct.mro()]
        assert Point(1, 2) == Point(1, 2)

    def test_defstruct_module(self):
        Test = defstruct("Test", [], module="testmod")
        assert Test.__module__ == "testmod"

    def test_defstruct_module_none(self):
        Test = defstruct("Test", [], module=None)
        assert Test.__module__ == "tests.unit.test_struct"

    def test_defstruct_module_with_python_metaclass_new(self):
        # The class belongs to the caller's module, even with a Python __new__.
        with temp_module(
            "from typing import ClassVar\nfrom msgspec import defstruct"
        ) as mod:
            mod.Base = self.CustomBase
            mod.fields = ["x", "y", ("cv", "ClassVar[int]", 1)]
            exec("Point = defstruct('Point', fields, bases=(Base,))", mod.__dict__)
            assert mod.Point.__module__ == mod.__name__
            assert mod.Point.__struct_fields__ == ("x", "y")
            assert mod.Point.cv == 1
            point = mod.Point(1, 2)
            assert pickle.loads(pickle.dumps(point)) == point

    @pytest.mark.parametrize("base, value", [(Struct, None), (CustomBase, 123)])
    def test_defstruct_module_namespace_precedence(self, base, value):
        namespace = {"__module__": value}
        Test = defstruct("Test", [], bases=(base,), module=None, namespace=namespace)
        assert Test.__module__ == value

        Test = defstruct(
            "Test", [], bases=(base,), module="testmod", namespace=namespace
        )
        assert Test.__module__ == "testmod"
        assert namespace == {"__module__": value}

    @pytest.mark.parametrize("base", [Struct, CustomBase])
    def test_defstruct_module_missing_globals_name(self, base):
        scope = {"Base": base, "defstruct": defstruct}
        exec(
            "Expected = type(Base)('Expected', (Base,), {})\n"
            "Actual = defstruct('Actual', [], bases=(Base,))\n",
            scope,
        )
        assert "__name__" not in scope
        missing = object()
        assert getattr(scope["Actual"], "__module__", missing) == getattr(
            scope["Expected"], "__module__", missing
        )

    @pytest.mark.parametrize("base", [Struct, CustomBase])
    def test_defstruct_module_namespace_lookup_error(self, base):
        error = RuntimeError("module namespace lookup failed")

        class RaisingKey:
            def __hash__(self):
                return hash("__module__")

            def __eq__(self, other):
                raise error

        with pytest.raises(RuntimeError) as raised:
            defstruct("Test", [], bases=(base,), namespace={RaisingKey(): "value"})
        assert raised.value is error

    def test_defstruct_metaclass_new_returns_non_struct(self):
        # On `main` this crashed the interpreter; class syntax returns the
        # value as-is, so `defstruct` must too.
        class CustomMeta(msgspec.StructMeta):
            def __new__(mcls, name, bases, namespace, **kwargs):
                if name == "Base":
                    return super().__new__(mcls, name, bases, namespace, **kwargs)
                return 42

        class Base(Struct, metaclass=CustomMeta):
            pass

        class Static(Base):
            x: int

        Dynamic = defstruct("Dynamic", ["x"], bases=(Base,))
        assert Dynamic == Static == 42

    @pytest.mark.parametrize("base", [Struct, CustomBase])
    @pytest.mark.parametrize("registered", [False, True])
    def test_defstruct_classvar_caller_globals(self, base, registered):
        # The caller may have no module or different globals from sys.modules.
        with temp_module("") as mod:
            name = mod.__name__ if registered else "_defstruct_generated"
            assert (name in sys.modules) is registered
            fields = [
                ("x", int),
                ("a", "ClassVar[int]", 1),
                ("b", "typing.ClassVar[int]", 2),
            ]
            scope = dict(__name__=name, Base=base, defstruct=defstruct, fields=fields)
            exec(
                "import typing\n"
                "from typing import ClassVar\n"
                "T = defstruct('T', fields, bases=(Base,), module=None)",
                scope,
            )
            T = scope["T"]
            assert T.__module__ == name
            assert T.__struct_fields__ == ("x",)
            assert (T.a, T.b) == (1, 2)
            assert "__msgspec_defstruct_globals__" not in T.__dict__

    @pytest.mark.parametrize("base", [Struct, CustomBase])
    def test_defstruct_caller_globals_name_collision(self, base):
        key = "__msgspec_defstruct_globals__"
        Dynamic = defstruct("Dynamic", [key], bases=(base,))
        assert getattr(Dynamic(1), key) == 1

        class Static(base):
            __msgspec_defstruct_globals__ = 2

        assert Static.__msgspec_defstruct_globals__ == 2

    @pytest.mark.parametrize("copy_annotations", [False, True])
    def test_defstruct_nested_metaclass_copies_namespace(self, copy_annotations):
        class Meta(msgspec.StructMeta):
            def __new__(mcls, name, bases, namespace):
                if name == "Outer":
                    assert set(namespace) == {"__module__", "__annotations__", "cv"}
                    inner = defstruct("Inner", [("cv", "ClassVar[int]", 2)])
                    assert inner.__struct_fields__ == ("cv",)
                    with pytest.raises(ValueError, match="nested failure"):
                        defstruct("Rejected", [], bases=bases)
                elif name == "Rejected":
                    raise ValueError("nested failure")
                namespace = namespace.copy()
                if copy_annotations and name == "Outer":
                    namespace["__annotations__"] = namespace["__annotations__"].copy()
                return super().__new__(mcls, name, bases, namespace)

        class Base(Struct, metaclass=Meta):
            pass

        scope = {"__name__": "_defstruct_outer", "Base": Base, "defstruct": defstruct}
        exec(
            "from typing import ClassVar\n"
            "Outer = defstruct('Outer', [('cv', 'ClassVar[int]', 1)], bases=(Base,))",
            scope,
        )
        assert scope["Outer"].__struct_fields__ == ()
        assert scope["Outer"].cv == 1

    def test_defstruct_nested_explicit_module(self):
        class Meta(msgspec.StructMeta):
            def __new__(mcls, name, bases, namespace):
                if namespace.get("cv") == 1:
                    inner = defstruct(
                        name,
                        [("cv", "ClassVar[int]", 2)],
                        bases=bases,
                        module=namespace["__module__"],
                    )
                    assert inner.__struct_fields__ == ("cv",)
                    namespace = namespace.copy()
                    namespace["__annotations__"] = namespace["__annotations__"].copy()
                return super().__new__(mcls, name, bases, namespace)

        class Base(Struct, metaclass=Meta):
            pass

        with temp_module("") as mod:
            scope = {"__name__": mod.__name__, "Base": Base, "defstruct": defstruct}
            exec(
                "from typing import ClassVar\n"
                "T = defstruct('T', [('cv', 'ClassVar[int]', 1)], bases=(Base,))",
                scope,
            )
            assert scope["T"].__struct_fields__ == ()

    def test_defstruct_namespace(self):
        Test = defstruct(
            "Test", ["x", "y"], namespace={"add": lambda self: self.x + self.y}
        )
        t = Test(1, 2)
        assert t.add() == 3

    def test_defstruct_namespace_none(self):
        Test = defstruct("Test", [], namespace=None)
        assert Test() == Test()  # smoketest

    def test_defstruct_kw_only(self):
        Test = defstruct("Test", ["x", "y"], kw_only=True)
        t = Test(x=1, y=2)
        assert t.x == 1 and t.y == 2
        with pytest.raises(TypeError, match="Extra positional arguments"):
            Test(1, 2)

    @pytest.mark.parametrize(
        "option, default",
        [
            ("repr_omit_defaults", False),
            ("omit_defaults", False),
            ("forbid_unknown_fields", False),
            ("frozen", False),
            ("order", False),
            ("eq", True),
            ("array_like", False),
            ("gc", True),
        ],
    )
    def test_defstruct_bool_options(self, option, default):
        Test = defstruct("Test", [], **{option: True})
        assert getattr(Test.__struct_config__, option) is True

        Test = defstruct("Test", [], **{option: False})
        assert getattr(Test.__struct_config__, option) is False

        Test = defstruct("Test", [])
        assert getattr(Test.__struct_config__, option) is default

    def test_defstruct_weakref(self):
        Test = defstruct("Test", [])
        assert Test.__weakrefoffset__ == 0
        assert not Test.__struct_config__.weakref

        Test = defstruct("Test", [], weakref=False)
        assert Test.__weakrefoffset__ == 0
        assert not Test.__struct_config__.weakref

        Test = defstruct("Test", [], weakref=True)
        assert Test.__weakrefoffset__ != 0
        assert Test.__struct_config__.weakref

    def test_defstruct_dict(self):
        Test = defstruct("Test", [])
        assert not hasattr(Test(), "__dict__")
        assert not Test.__struct_config__.dict

        Test = defstruct("Test", [], dict=False)
        assert not hasattr(Test(), "__dict__")
        assert not Test.__struct_config__.dict

        Test = defstruct("Test", [], dict=True)
        assert hasattr(Test(), "__dict__")
        assert Test.__struct_config__.dict

    def test_defstruct_cache_hash(self):
        Test = defstruct("Test", [], frozen=True)
        assert not Test.__struct_config__.cache_hash

        Test = defstruct("Test", [], frozen=True, cache_hash=False)
        assert not Test.__struct_config__.cache_hash

        Test = defstruct("Test", [], frozen=True, cache_hash=True)
        assert Test.__struct_config__.cache_hash

    def test_defstruct_tag_and_tag_field(self):
        Test = defstruct("Test", [], tag=True)
        assert Test.__struct_config__.tag == "Test"

        Test = defstruct("Test", [], namespace={"__qualname__": "Foo.Test"}, tag=True)
        assert Test.__struct_config__.tag == "Foo.Test"

        Test = defstruct("Test", [], tag="mytag", tag_field="mytagfield")
        config = Test.__struct_config__
        assert config.tag_field == "mytagfield"
        assert config.tag == "mytag"

    def test_defstruct_rename(self):
        Test = defstruct("Test", ["my_field"], rename="camel")
        assert Test.__struct_fields__ == ("my_field",)
        assert Test.__struct_encode_fields__ == ("myField",)


@pytest.fixture(params=["structs.replace", "copy.replace"])
def replace(request):
    if request.param == "structs.replace":
        return msgspec.structs.replace
    else:
        return copy_replace


class TestReplace:
    def test_replace_not_a_struct(self):
        with pytest.raises(TypeError, match="`struct` must be a `msgspec.Struct`"):
            msgspec.structs.replace(1, x=2)

    def test_replace_no_kwargs(self, replace):
        p = Point(1, 2)
        assert replace(p) == p

    def test_replace_kwargs(self, replace):
        p = Point(1, 2)
        assert replace(p, x=3) == Point(3, 2)
        assert replace(p, y=4) == Point(1, 4)
        assert replace(p, x=3, y=4) == Point(3, 4)

    def test_replace_unknown_field(self, replace):
        p = Point(1, 2)
        with pytest.raises(TypeError, match="`Point` has no field 'oops'"):
            replace(p, oops=3)

    def test_replace_errors_unset_fields(self, replace):
        p = Point(1, 2)
        del p.x

        with pytest.raises(AttributeError, match="Struct field 'x' is unset"):
            replace(p)

        with pytest.raises(AttributeError, match="Struct field 'x' is unset"):
            replace(p, y=1)

        assert replace(p, x=3) == Point(3, 2)

    def test_replace_frozen(self, replace):
        class Test(msgspec.Struct, frozen=True):
            x: int
            y: int

        assert replace(Test(1, 2), x=3) == Test(3, 2)

    def test_replace_gc_delayed_tracking(self, replace):
        class Test(msgspec.Struct):
            x: int
            y: list[int] | None

        obj = Test(1, None)
        assert not gc.is_tracked(replace(obj))
        assert not gc.is_tracked(replace(obj, x=10))
        assert not gc.is_tracked(replace(obj, y=None))
        assert gc.is_tracked(replace(obj, y=[1, 2, 3]))

        obj = Test(1, [1, 2, 3])
        assert gc.is_tracked(replace(obj))
        assert gc.is_tracked(replace(obj, x=1))
        assert not gc.is_tracked(replace(obj, y=None))

    def test_replace_gc_false(self, replace):
        class Test(msgspec.Struct, gc=False):
            x: int
            y: list[int]

        res = replace(Test(1, [1, 2]), x=3)
        assert res == Test(3, [1, 2])
        assert not gc.is_tracked(res)

    def test_replace_reference_counts(self, replace):
        class Test(msgspec.Struct):
            x: Any
            y: int

        x = object()
        t = Test(x, 1)

        x_count = sys.getrefcount(x)

        t2 = replace(t)
        assert sys.getrefcount(x) == x_count + 1
        del t2

        t2 = replace(t, x=None)
        assert sys.getrefcount(x) == x_count
        del t2

        t2 = replace(t, y=2)
        assert sys.getrefcount(x) == x_count + 1
        del t2

        x2 = object()
        x2_count = sys.getrefcount(x2)
        t2 = replace(t, x=x2)
        assert sys.getrefcount(x) == x_count
        assert sys.getrefcount(x2) == x2_count + 1
        del t2

    def test_replace_calls_post_init(self, replace):
        count = 0

        class Ex(Struct):
            def __post_init__(self):
                nonlocal count
                count += 1

        x1 = Ex()
        assert count == 1
        x2 = replace(x1)
        assert x1 == x2
        assert count == 2


class TestAsDictAndAsTuple:
    def test_asdict(self):
        x = Point(1, 2)
        assert msgspec.structs.asdict(x) == {"x": 1, "y": 2}

    def test_astuple(self):
        x = Point(1, 2)
        assert msgspec.structs.astuple(x) == (1, 2)

    @pytest.mark.parametrize("func", [msgspec.structs.asdict, msgspec.structs.astuple])
    def test_errors(self, func):
        with pytest.raises(TypeError):
            func(1)

        x = Point(1, 2)
        del x.y

        with pytest.raises(AttributeError):
            func(x)


class TestInspectFields:
    def test_fields_bad_arg(self):
        T = TypeVar("T")

        class Bad(Generic[T]):
            x: T

        for val in [1, int, Bad, Bad[int]]:
            with pytest.raises(TypeError, match="struct type or instance"):
                msgspec.structs.fields(val)

    def test_fields_struct_meta(self):
        class CustomMeta(msgspec.StructMeta):
            pass

        class Base(metaclass=CustomMeta):
            pass

        class Model(Base):
            pass

        assert msgspec.structs.fields(Model) == ()

    def test_fields_struct_meta_instance(self):
        class CustomMeta(msgspec.StructMeta):
            pass

        class Base(metaclass=CustomMeta):
            pass

        class Model(Base):
            pass

        assert msgspec.structs.fields(Model()) == ()

    def test_fields_no_fields(self):
        assert msgspec.structs.fields(msgspec.Struct) == ()

    @pytest.mark.parametrize("instance", [False, True])
    def test_fields(self, instance):
        def factory():
            return 1

        class Example(msgspec.Struct):
            x: int
            y: int = 0
            z: int = msgspec.field(default_factory=factory)

        arg = Example(1, 2, 3) if instance else Example
        fields = msgspec.structs.fields(arg)
        x_field, y_field, z_field = fields

        assert x_field.required
        assert x_field.default is NODEFAULT
        assert x_field.default_factory is NODEFAULT

        assert not y_field.required
        assert y_field.default == 0
        assert y_field.default_factory is NODEFAULT

        assert not z_field.required
        assert z_field.default is NODEFAULT
        assert z_field.default_factory is factory

    def test_fields_keyword_only(self):
        class Example(msgspec.Struct, kw_only=True):
            a: int
            b: int = 1
            c: int
            d: int = 2

        sol = (
            msgspec.structs.FieldInfo("a", "a", int),
            msgspec.structs.FieldInfo("b", "b", int, default=1),
            msgspec.structs.FieldInfo("c", "c", int),
            msgspec.structs.FieldInfo("d", "d", int, default=2),
        )
        assert msgspec.structs.fields(Example) == sol

    def test_fields_encode_name(self):
        class Example(msgspec.Struct, rename="camel"):
            field_one: int
            field_two: int

        sol = (
            msgspec.structs.FieldInfo("field_one", "fieldOne", int),
            msgspec.structs.FieldInfo("field_two", "fieldTwo", int),
        )

        assert msgspec.structs.fields(Example) == sol

    def test_fields_generic(self):
        T = TypeVar("T")

        class Example(msgspec.Struct, Generic[T]):
            x: T
            y: int

        sol = (
            msgspec.structs.FieldInfo("x", "x", T),
            msgspec.structs.FieldInfo("y", "y", int),
        )
        assert msgspec.structs.fields(Example) == sol
        assert msgspec.structs.fields(Example(1, 2)) == sol

        sol = (
            msgspec.structs.FieldInfo("x", "x", str),
            msgspec.structs.FieldInfo("y", "y", int),
        )
        assert msgspec.structs.fields(Example[str])


class TestClassVar:
    def case1(self):
        return """
        from typing import ClassVar
        from msgspec import Struct

        class Ex(Struct):
            a: int
            cv1: ClassVar
            b: int
            cv2: ClassVar[int] = 1
        """

    def case2(self):
        return """
        import typing
        from msgspec import Struct

        class Ex(Struct):
            a: int
            cv1: typing.ClassVar
            b: int
            cv2: typing.ClassVar[int] = 1
        """

    def case3(self):
        return """
        import typing
        from msgspec import Struct

        ClassVar = typing.List

        class Ex(Struct):
            a: ClassVar
            b: ClassVar[int]
            cv2: typing.ClassVar[int] = 1
        """

    def case4(self):
        return """
        from typing import ClassVar, List
        from msgspec import Struct

        class typing:
            ClassVar = List

        class Ex(Struct):
            a: typing.ClassVar
            b: typing.ClassVar[int]
            cv2: ClassVar[int] = 1
        """

    def case5(self):
        """Annotations that start with `ClassVar`/`typing.ClassVar` but don't
        end there aren't treated as false-positives"""
        return """
        from typing import ClassVar, List
        from msgspec import Struct

        ClassVariable = List

        class typing:
            ClassVariable = List

        class Ex(Struct):
            a: typing.ClassVariable
            b: ClassVariable[int]
            cv2: ClassVar[int] = 1
        """

    @pytest.mark.parametrize("case", [1, 2, 3, 4, 5])
    @pytest.mark.parametrize("future_annotations", [True, False])
    def test_classvar(self, case, future_annotations):
        source = getattr(self, f"case{case}")()
        if future_annotations:
            source = "from __future__ import annotations\n" + textwrap.dedent(source)
        with temp_module(source) as mod:
            assert mod.Ex.__struct_fields__ == ("a", "b")
            assert not hasattr(mod.Ex, "cv1")
            assert mod.Ex.cv2 == 1

    def test_classvar_string_annotation_without_module(self):
        source = """
        from typing import ClassVar
        from msgspec import Struct

        namespace = {"__annotations__": {"a": int, "cv": "ClassVar[int]"}, "cv": 1}
        Ex = type(Struct)("Ex", (Struct,), namespace)
        """
        with temp_module(source) as mod:
            assert mod.Ex.__module__ == mod.__name__
            assert mod.Ex.__struct_fields__ == ("a",)
            assert mod.Ex.cv == 1

    def test_classvar_string_annotation_module_not_loaded(self):
        with pytest.raises(KeyError, match="is not loaded"):

            class Ex(Struct):
                __module__ = "not_a_loaded_module"
                cv: "ClassVar[int]" = 1  # noqa: F821

    def test_classvar_string_annotation_unhashable_module(self):
        with pytest.raises(TypeError, match="unhashable"):

            class Ex(Struct):
                __module__ = []
                cv: "ClassVar[int]" = 1  # noqa: F821

    @pytest.mark.parametrize("default", ["", " = 1"])
    @pytest.mark.parametrize("annotation", ["typing.ClassVar", "typing.ClassVar[int]"])
    def test_wrong_classvar(self, annotation, default):
        # See https://github.com/msgspec/msgspec/issues/1096 and #1221
        source = f"""
        from __future__ import annotations
        from msgspec import Struct

        class typing:
            pass

        class Ex(Struct):
            a: {annotation}{default}
        """
        with pytest.raises(
            AttributeError,
            match="'typing' has no attribute 'ClassVar'",
        ):
            with temp_module(source):
                pass  # Class creation must raise, not abort the interpreter.

    @pytest.mark.parametrize("default", ["", " = 1"])
    def test_classvar_attribute_lookup_error(self, default):
        source = f"""
        from __future__ import annotations
        from msgspec import Struct

        class Namespace:
            @property
            def ClassVar(self):
                raise RuntimeError("classvar lookup failed")

        typing = Namespace()

        class Ex(Struct):
            a: typing.ClassVar[int]{default}
        """
        with pytest.raises(RuntimeError, match="classvar lookup failed"):
            with temp_module(source):
                pass

    @pytest.mark.parametrize("default", ["", " = 1"])
    def test_classvar_no_attribute(self, default):
        source = f"""
        from __future__ import annotations
        from msgspec import Struct

        class Namespace: ...

        typing = Namespace()

        class Ex(Struct):
            a: typing.ClassVar[int]{default}
        """
        with pytest.raises(AttributeError, match="ClassVar"):
            with temp_module(source):
                pass

    @pytest.mark.parametrize("default", ["", " = 1"])
    def test_classvar_no_typing_in_namespace(self, default):
        source = f"""
        from msgspec import Struct

        class Ex(Struct):
            a: "typing.ClassVar[int]"{default}
        """
        with temp_module(source) as mod:
            assert mod.Ex.__struct_fields__ == ("a",)

    @pytest.mark.parametrize("default", ["", " = 1"])
    def test_classvar_not_in_namespace(self, default):
        source = f"""
        from msgspec import Struct

        class Ex(Struct):
            a: "ClassVar[int]"{default}
        """
        with temp_module(source) as mod:
            assert mod.Ex.__struct_fields__ == ("a",)


class TestPostInit:
    def test_post_init(self):
        called = False
        singleton = object()

        class Ex(Struct):
            x: int

            def __post_init__(self):
                nonlocal called
                called = True
                return singleton

        Ex(1)
        assert called
        # Return value is decref'd
        assert sys.getrefcount(singleton) <= 2  # 1 for ref, 1 for call

    def test_post_init_errors(self):
        class Ex(Struct):
            x: int

            def __post_init__(self):
                raise ValueError("Oh no!")

        with pytest.raises(ValueError, match="Oh no!"):
            Ex(1)

    def test_post_init_invalid(self):
        class Bad1(Struct):
            __post_init__ = 1

        class Bad2(Struct):
            def __post_init__(self, other):
                pass

        with pytest.raises(TypeError):
            Bad1()

        with pytest.raises(TypeError):
            Bad2()

    def test_post_init_lookup_error_propagates(self):
        class Raises:
            def __get__(self, obj, typ=None):
                raise ZeroDivisionError("oops")

        class Missing:
            def __get__(self, obj, typ=None):
                raise AttributeError("missing")

        with pytest.raises(ZeroDivisionError, match="oops"):

            class Ex(Struct):
                x: int
                __post_init__ = Raises()

        # AttributeError still means "no __post_init__ defined"
        class Ex2(Struct):
            x: int
            __post_init__ = Missing()

        assert Ex2(1).x == 1

    def test_post_init_inheritance(self):
        called = False

        class Base:
            def __post_init__(self):
                nonlocal called
                called = True

        class Ex(Struct, Base):
            x: int

        Ex(1)
        assert called

    def test_post_init_not_called_on_copy(self):
        count = 0

        class Ex(Struct):
            def __post_init__(self):
                nonlocal count
                count += 1

        x1 = Ex()
        assert count == 1
        x2 = x1.__copy__()
        assert x1 == x2
        assert count == 1


class TestForwardReferences:
    """Quoted forward refs work on all supported Pythons. Unquoted forward
    refs are only valid under PEP 649 deferred annotations (3.14+).
    """

    def test_quoted_forward_reference_struct_fields(self):
        source = """
        import msgspec

        class Outer(msgspec.Struct):
            inner: "Inner"

        class Inner(msgspec.Struct):
            value: int
        """
        with temp_module(source) as mod:
            assert mod.Outer.__struct_fields__ == ("inner",)
            msg = mod.Outer(mod.Inner(1))
            assert msgspec.json.decode(msgspec.json.encode(msg), type=mod.Outer) == msg

    def test_future_annotations_forward_reference_struct_fields(self):
        source = """
        from __future__ import annotations
        import msgspec

        class Outer(msgspec.Struct):
            inner: Inner

        class Inner(msgspec.Struct):
            value: int
        """
        with temp_module(source) as mod:
            assert mod.Outer.__struct_fields__ == ("inner",)
            msg = mod.Outer(mod.Inner(1))
            assert msgspec.json.decode(msgspec.json.encode(msg), type=mod.Outer) == msg

    @pytest.mark.skipif(
        sys.version_info < (3, 14),
        reason="unquoted forward references require PEP 649 (Python 3.14+)",
    )
    def test_unquoted_forward_reference_struct_fields(self):
        source = """
        import msgspec

        class Outer(msgspec.Struct):
            inner: Inner

        class Inner(msgspec.Struct):
            value: int
        """
        with temp_module(source) as mod:
            assert mod.Outer.__struct_fields__ == ("inner",)
            assert mod.Outer.__annotations__["inner"] is mod.Inner
            msg = mod.Outer(mod.Inner(1))
            assert msgspec.json.decode(msgspec.json.encode(msg), type=mod.Outer) == msg

    @pytest.mark.skipif(
        sys.version_info < (3, 14),
        reason="unquoted forward references require PEP 649 (Python 3.14+)",
    )
    def test_unquoted_forward_reference_generic_container(self):
        source = """
        import msgspec

        class Outer(msgspec.Struct):
            items: list[Inner]

        class Inner(msgspec.Struct):
            value: int
        """
        with temp_module(source) as mod:
            assert mod.Outer.__struct_fields__ == ("items",)
            msg = mod.Outer([mod.Inner(1), mod.Inner(2)])
            assert msgspec.json.decode(msgspec.json.encode(msg), type=mod.Outer) == msg

    @pytest.mark.skipif(
        sys.version_info < (3, 14),
        reason="unquoted forward references require PEP 649 (Python 3.14+)",
    )
    def test_unquoted_mutual_forward_references(self):
        source = """
        import msgspec

        class Node(msgspec.Struct):
            value: int
            child: Node | None = None
        """
        with temp_module(source) as mod:
            assert mod.Node.__struct_fields__ == ("value", "child")
            msg = mod.Node(1, mod.Node(2))
            assert msgspec.json.decode(msgspec.json.encode(msg), type=mod.Node) == msg
