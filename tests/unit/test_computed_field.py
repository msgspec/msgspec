import gc
import sys
import weakref
from functools import partial

import pytest

import msgspec
from msgspec import UNSET, Struct, ValidationError, computed_field, defstruct

from .utils import emscripten_stack_limited


@pytest.fixture(params=["json", "msgpack", "builtins", "yaml", "toml"])
def proto(request):
    """An `(encode, decode)` pair for each format"""
    if request.param == "builtins":
        return msgspec.to_builtins, partial(msgspec.convert, type=dict)
    if request.param == "yaml":
        pytest.importorskip("yaml")
    if request.param == "toml":
        pytest.importorskip("tomli_w")
        pytest.importorskip("tomllib" if sys.version_info >= (3, 11) else "tomli")
    mod = getattr(msgspec, request.param)
    return mod.encode, mod.decode


def decoder(proto, type):
    return partial(proto[1], type=type)


@pytest.fixture(params=[None, "deterministic", "sorted"])
def order(request):
    return request.param


class Circle(Struct):
    radius: int

    @computed_field
    def diameter(self) -> int:
        """Twice the radius"""
        return self.radius * 2


class TestDefinition:
    def test_reads_like_a_property(self):
        c = Circle(1)
        assert c.diameter == 2
        c.radius = 5
        assert c.diameter == 10
        assert Circle.diameter.__doc__ == "Twice the radius"
        with pytest.raises(AttributeError):
            c.diameter = 1

    def test_is_not_a_stored_field(self):
        assert Circle.__struct_fields__ == ("radius",)
        assert repr(Circle(1)) == "Circle(radius=1)"
        assert msgspec.structs.asdict(Circle(1)) == {"radius": 1}
        assert msgspec.structs.replace(Circle(1), radius=2).diameter == 4
        with pytest.raises(TypeError):
            Circle(radius=1, diameter=2)

    @pytest.mark.parametrize("arg", [None, 1, property(lambda self: 1)])
    def test_getter_not_callable(self, arg):
        with pytest.raises(TypeError, match="must decorate a method"):
            computed_field(arg)

    def test_name_of_a_field(self):
        with pytest.raises(TypeError, match="'x' cannot be both"):

            class Ex(Struct):
                x: int

                @computed_field
                def x(self):
                    return 1

    def test_name_of_an_inherited_field(self):
        with pytest.raises(TypeError, match="'radius' cannot be both"):

            class Ex(Circle):
                @computed_field
                def radius(self):
                    return 1

    @pytest.mark.parametrize(
        "config",
        [
            {"rename": {"x": "z", "y": "z"}},
            {"rename": {"y": "x"}},
            {"tag_field": "y", "tag": True},
        ],
    )
    def test_encoded_name_conflicts(self, config):
        with pytest.raises(ValueError, match="conflicts with another field"):

            class Ex(Struct, **config):
                x: int

                @computed_field
                def y(self):
                    return 1

    def test_encoded_names_of_two_computed_fields_conflict(self):
        with pytest.raises(ValueError, match="'x' conflicts with another field"):

            class Ex(Struct, rename=lambda name: "x"):
                @computed_field
                def a(self):
                    return 1

                @computed_field
                def b(self):
                    return 1

    def test_encoded_name_needs_escapes(self):
        with pytest.raises(ValueError, match="must not contain"):
            defstruct("Ex", [], namespace={'a"b': computed_field(lambda self: 1)})

    @pytest.mark.filterwarnings("ignore:non-string key")
    def test_name_is_not_a_string(self):
        with pytest.raises(TypeError, match="must be strings"):
            defstruct("Ex", [], namespace={1: computed_field(lambda self: 1)})

    def test_array_like(self):
        with pytest.raises(ValueError, match="array_like=True"):

            class Ex(Circle, array_like=True):
                pass

    @pytest.mark.parametrize("gc_flag", [True, False])
    def test_class_is_garbage_collected(self, gc_flag, proto, order):
        class Base(Struct, gc=gc_flag):
            @computed_field
            def x(self):
                return 1

        def make():
            class Ex(Base, gc=gc_flag):
                @computed_field
                def x(self):
                    return super().x + 1

            assert proto[1](proto[0](Ex(), order=order)) == {"x": 2}
            return weakref.ref(Ex)

        ref = make()
        gc.collect()
        assert ref() is None


class TestInheritance:
    def test_order_and_override(self):
        class Sub(Circle):
            name: str

            @computed_field
            def label(self):
                return f"{self.name}={self.diameter}"

            @computed_field
            def diameter(self):
                return super().diameter + 1

        assert msgspec.json.encode(Sub(1, "a")) == (
            b'{"radius":1,"name":"a","diameter":3,"label":"a=3"}'
        )

    def test_replaced_in_subclass(self):
        class Descriptor:
            def __get__(self, obj, cls=None):
                raise RuntimeError("must not run")

        class AsConstant(Circle):
            diameter = 1

        class AsProperty(Circle):
            @property
            def diameter(self):
                return 1

        class AsDescriptor(Circle):
            diameter = Descriptor()

        class AsField(Circle, forbid_unknown_fields=True):
            diameter: int

        class Name(str):
            pass

        AsOddName = type(Circle)("AsOddName", (Circle,), {Name("diameter"): 1})

        for cls in (AsConstant, AsOddName, AsProperty, AsDescriptor):

            class Sub(cls):
                pass

            assert msgspec.to_builtins(cls(1)) == {"radius": 1}
            assert msgspec.to_builtins(Sub(1)) == {"radius": 1}
        msg = {"radius": 1, "diameter": 7}
        assert msgspec.to_builtins(msgspec.convert(msg, AsField)) == msg

    def test_mixin(self):
        class Mixin:
            @computed_field
            def next_id(self):
                return self.id + 1

        class Ex(Mixin, Struct, rename="camel"):
            id: int

        class Sub(Ex, rename="kebab"):
            pass

        assert msgspec.to_builtins(Ex(1)) == {"id": 1, "nextId": 2}
        assert msgspec.to_builtins(Sub(1)) == {"id": 1, "nextId": 2}

    def test_rename(self, proto, order):
        class Base(Struct, rename="camel", forbid_unknown_fields=True):
            first_name: str

            @computed_field
            def full_name(self):
                return self.first_name + "!"

        class Sub(Base):
            pass

        class Override(Base, rename="kebab"):
            @computed_field
            def full_name(self):
                return "?"

        encode, decode = proto
        for cls, key, val in [
            (Base, "fullName", "a!"),
            (Sub, "fullName", "a!"),
            (Override, "full-name", "?"),
        ]:
            msg = encode(cls("a"), order=order)
            assert decode(msg) == {"firstName": "a", key: val}
            assert decoder(proto, cls)(msg) == cls("a")

    def test_rename_same_getter(self):
        field = computed_field(lambda self: 1)

        class Base(Struct, rename="camel"):
            foo_bar = field
            foo_baz = field

        class Removed(Base):
            foo_bar = None

        class Mixin:
            foo_bar = field

        class Kebab(Base, rename="kebab"):
            foo_bar = field

        class Child(Base):
            pass

        class Diamond(Child, Kebab):
            pass

        class FromMixin(Mixin, Removed, rename="upper"):
            pass

        assert msgspec.to_builtins(Base()) == {"fooBar": 1, "fooBaz": 1}
        assert msgspec.to_builtins(Kebab()) == {"foo-bar": 1, "fooBaz": 1}
        assert msgspec.to_builtins(Diamond()) == {"foo-bar": 1, "fooBaz": 1}
        assert msgspec.to_builtins(FromMixin()) == {"FOO_BAR": 1, "fooBaz": 1}

    def test_changed_after_definition(self):
        class Mixin:
            @computed_field
            def foo_bar(self):
                return 1

        class Base(Mixin, Struct, rename="camel"):
            @computed_field
            def foo_bar(self):
                return 2

        del Base.foo_bar

        class Sub(Base):
            pass

        assert Sub().foo_bar == 1
        assert msgspec.to_builtins(Sub()) == {"fooBar": 1}

    def test_changed_during_definition(self):
        class Name(str):
            __hash__ = str.__hash__

            def __eq__(self, other):
                if "keep" in vars(Mixin):
                    del Mixin.keep
                    for i in range(100):
                        setattr(Mixin, f"x{i}", i)
                return str.__eq__(self, other)

        class Base(Struct):
            @computed_field
            def foo(self):
                return 1

        Mixin = type(
            "Mixin", (), {Name("foo"): 1, "keep": computed_field(lambda self: 2)}
        )

        class Sub(Mixin, Base):
            pass

        assert msgspec.to_builtins(Sub()) == {"keep": 2}

    def test_diamond(self):
        class A(Struct, rename={"x": "a"}):
            @computed_field
            def x(self):
                return 1

        class B(A):
            pass

        class C(A, rename={"x": "c"}):
            @computed_field
            def x(self):
                return 2

        class D(B, C):
            pass

        assert msgspec.to_builtins(D()) == {"c": 2}


class TestEncode:
    def test_encode(self, proto, order):
        class Ex(Struct, tag="t", omit_defaults=True):
            z: int
            y: int = 0

            @computed_field
            def b(self):
                return self.z + 1

            @computed_field
            def a(self):
                return 1.5

        encode, decode = proto
        msg = decode(encode(Ex(2), order=order))
        assert msg == {"type": "t", "z": 2, "b": 3, "a": 1.5}
        if order == "sorted":
            assert list(msg) == ["a", "b", "type", "z"]
        else:
            assert list(msg) == ["type", "z", "b", "a"]

    def test_nested(self, proto, order):
        class Ex(Struct):
            @computed_field
            def x(self):
                return {"k": [Circle(1)]}

        encode, decode = proto
        assert decode(encode(Ex(), order=order)) == {
            "x": {"k": [{"radius": 1, "diameter": 2}]}
        }

    @pytest.mark.parametrize("nfields", [0, 14, 15, 16])
    def test_unset_is_omitted(self, proto, order, nfields):
        Ex = defstruct(
            "Ex",
            [(f"f{i}", int, i) for i in range(nfields)],
            namespace={
                "a": computed_field(lambda self: UNSET),
                "b": computed_field(lambda self: 1),
            },
        )
        encode, decode = proto
        assert decode(encode(Ex(), order=order)) == {
            **{f"f{i}": i for i in range(nfields)},
            "b": 1,
        }

    def test_unset_is_omitted_msgpack_map32(self):
        Ex = defstruct(
            "Ex",
            [(f"f{i}", int, i) for i in range(2**16 - 1)],
            namespace={"a": computed_field(lambda self: UNSET)},
        )
        msg = msgspec.msgpack.decode(msgspec.msgpack.encode(Ex()))
        assert msg == {f"f{i}": i for i in range(2**16 - 1)}

    def test_only_unset(self, proto, order):
        class Ex(Struct):
            @computed_field
            def a(self):
                return UNSET

        encode, decode = proto
        assert decode(encode(Ex(), order=order)) == {}

    def test_error_in_getter(self, proto, order):
        class Ex(Struct):
            x: int

            @computed_field
            def y(self):
                return 1 // self.x

        with pytest.raises(ZeroDivisionError):
            proto[0](Ex(0), order=order)

    @emscripten_stack_limited
    def test_getter_returns_self(self, proto, order):
        class Ex(Struct):
            @computed_field
            def x(self):
                return self

        with pytest.raises(RecursionError):
            proto[0](Ex(), order=order)

    def test_values_are_freed(self, proto, order):
        class Value(Struct, weakref=True):
            x: int

        class Ex(Struct):
            field: Value

            @computed_field
            def computed(self):
                refs.append(weakref.ref(self.field))
                value = Value(2)
                refs.append(weakref.ref(value))
                return value

        refs = []
        encode, decode = proto
        assert decode(encode(Ex(Value(1)), order=order)) == {
            "field": {"x": 1},
            "computed": {"x": 2},
        }
        gc.collect()
        assert [ref() for ref in refs] == [None, None]

    def test_getter_frees_the_struct(self, proto, order):
        class Ex(Struct):
            x: str

            @computed_field
            def first(self):
                structs.clear()
                return 1

            @computed_field
            def second(self):
                return self.x

        structs = [Ex("a" * 1000)]
        encode, decode = proto
        assert decode(encode({"k": structs}, order=order)) == {
            "k": [{"x": "a" * 1000, "first": 1, "second": "a" * 1000}]
        }

    def test_getter_replaces_field_values(self, proto, order):
        class Ex(Struct):
            x: str

            @computed_field
            def y(self):
                size = len(self.x)
                self.x = ""
                return "b" * size

        encode, decode = proto
        for size in (10, 1000):
            msg = encode(Ex("a" * size), order=order)
            assert decode(msg) == {"x": "a" * size, "y": "b" * size}

    @pytest.mark.parametrize("replace_class", [False, True])
    def test_nested_getter_frees_the_outer_struct(self, proto, order, replace_class):
        class Inner(Struct):
            @computed_field
            def x(self):
                if replace_class:
                    structs[0].__class__ = Swapped
                else:
                    structs.clear()
                gc.collect()
                for i in range(100):
                    defstruct(f"Ex{i}", [(f"field_{i}", int)])
                return 1

        class Base(Struct):
            inner: Inner

        class Swapped(Base):
            pass

        def make():
            class Outer(Base):
                @computed_field
                def y(self):
                    return type(self.inner) is Inner

            return Outer(Inner())

        structs = [make()]
        encode, decode = proto
        assert decode(encode({"k": structs}, order=order)) == {
            "k": [{"inner": {"x": 1}, "y": True}]
        }

    def test_getter_frees_the_class(self, proto, order):
        class Base(Struct, rename=lambda name: f"field_{name}"):
            a: int

        def make():
            class Ex(Base):
                b: int

                @computed_field
                def x(self):
                    self.__class__ = Swapped
                    gc.collect()
                    for i in range(100):
                        defstruct(f"Ex{i}", [(f"field_{i}", int)])
                    return 1

                @computed_field
                def y(self):
                    return 2

            return Ex(3, 4)

        class Swapped(Base):
            b: int

        encode, decode = proto
        assert decode(encode(make(), order=order)) == {
            "field_a": 3,
            "field_b": 4,
            "field_x": 1,
            "field_y": 2,
        }


class TestDecode:
    @pytest.mark.parametrize("forbid_unknown_fields", [False, True])
    @pytest.mark.parametrize("value", [7, "wrong type", {"nested": [1, 2]}])
    def test_incoming_value_is_ignored(self, proto, forbid_unknown_fields, value):
        class Ex(Circle, forbid_unknown_fields=forbid_unknown_fields):
            pass

        msg = proto[0]({"diameter": value, "radius": 3})
        res = decoder(proto, Ex)(msg)
        assert res == Ex(3)
        assert res.diameter == 6

    def test_other_unknown_fields_are_forbidden(self, proto):
        class Ex(Circle, forbid_unknown_fields=True):
            pass

        msg = proto[0]({"radius": 1, "diameter": 2, "diameters": 3})
        with pytest.raises(ValidationError, match="unknown field `diameters`"):
            decoder(proto, Ex)(msg)

    def test_tagged_union(self, proto, order):
        class A(Struct, tag=True, forbid_unknown_fields=True):
            x: int

            @computed_field
            def a(self):
                return self.x

        class B(A):
            pass

        msg = proto[0](B(1), order=order)
        assert decoder(proto, A | B)(msg) == B(1)

    def test_skipped_json_is_checked(self):
        class Ex(Circle, forbid_unknown_fields=True):
            pass

        with pytest.raises(msgspec.DecodeError, match="malformed"):
            msgspec.json.decode(b'{"radius":1,"diameter":[1 2]}', type=Ex)
