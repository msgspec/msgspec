"""SQLAlchemy ``Mapped`` annotations and mapped dataclass instances.

The stub tests build a ``Mapped`` generic with a SQLAlchemy module name and
never import SQLAlchemy. The tests at the bottom run only when SQLAlchemy 2
is installed.
"""

from dataclasses import MISSING, field, make_dataclass
from typing import Annotated, Generic, TypeVar

import pytest

import msgspec
from msgspec import Meta, ValidationError, inspect as mi

T = TypeVar("T")


class Mapped(Generic[T]):
    pass


class OtherMapped(Generic[T]):
    pass


class ExtMapped(Generic[T]):
    pass


class RootMapped(Generic[T]):
    pass


class WriteOnlyMapped(Generic[T]):
    pass


class DynamicMapped(Generic[T]):
    pass


# Set after class creation. CPython overwrites ``__module__`` from the class
# body, and ``__name__`` is what the decoder matches.
Mapped.__module__ = "sqlalchemy.orm.base"
OtherMapped.__name__ = "Mapped"
OtherMapped.__module__ = "sqlalchemy_fake"
ExtMapped.__name__ = "Mapped"
ExtMapped.__module__ = "sqlalchemy_ext"
RootMapped.__name__ = "Mapped"
RootMapped.__module__ = "sqlalchemy"
WriteOnlyMapped.__module__ = "sqlalchemy.orm"
DynamicMapped.__module__ = "sqlalchemy.orm"


class _Missing:
    pass


_MISSING = _Missing()


class _Instrumented:
    """Stand-in for InstrumentedAttribute.

    ``__get__`` returns a value when the key was never assigned, which is why
    ``PyObject_HasAttr`` cannot decide that a mapped field was omitted.
    """

    def __init__(self, name):
        self.name = name

    def __set__(self, obj, value):
        try:
            state = object.__getattribute__(obj, "_sa_instance_state")
        except AttributeError:
            raise AttributeError("no instance state") from None
        state[self.name] = value

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        state = object.__getattribute__(obj, "_sa_instance_state")
        if self.name not in state:
            return _MISSING
        return state[self.name]


class _Mapper:
    def __init__(self):
        self.configured = False
        self.calls = 0
        self.error = None

    def _check_configure(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        self.configured = True


class _Manager:
    def __init__(self, cls, mapper=None, is_mapped=True):
        self.class_ = cls
        self.mapper = mapper
        self._is_mapped = is_mapped
        self.setups = 0

    @property
    def is_mapped(self):
        return self._is_mapped

    def setup_instance(self, obj):
        self.setups += 1
        object.__setattr__(obj, "_sa_instance_state", {})


def _bind(cls, mapper=None, is_mapped=True):
    manager = _Manager(cls, mapper, is_mapped=is_mapped)
    for name in cls.__dataclass_fields__:
        setattr(cls, name, _Instrumented(name))
    cls._sa_class_manager = manager
    return manager


def _box(annotation, default=MISSING):
    if default is MISSING:
        fields = [("value", annotation)]
    else:
        fields = [("value", annotation, default)]
    return make_dataclass("Box", fields)


@pytest.fixture(params=["json", "msgpack"])
def proto(request):
    if request.param == "json":
        return msgspec.json
    return msgspec.msgpack


def _load(proto, obj, typ, **kwargs):
    return proto.decode(proto.encode(obj), type=typ, **kwargs)


def test_inspect_unwraps_sqlalchemy_mapped():
    cls = _box(Mapped[int])
    info = mi.type_info(cls)
    assert info.fields[0].type == mi.IntType()

    root = _box(RootMapped[str])
    assert mi.type_info(root).fields[0].type == mi.StrType()


def test_inspect_keeps_foreign_mapped_as_custom():
    for annotation in (
        OtherMapped[int],
        ExtMapped[str],
        WriteOnlyMapped[int],
        DynamicMapped[int],
    ):
        info = mi.type_info(_box(annotation))
        assert isinstance(info.fields[0].type, mi.CustomType)


@pytest.mark.parametrize(
    "annotation",
    [
        Mapped[Annotated[int, Meta(gt=1)]],
        Annotated[Mapped[int], Meta(gt=1)],
    ],
)
def test_inspect_mapped_annotated_constraints(annotation):
    info = mi.type_info(_box(annotation))
    assert info.fields[0].type == mi.IntType(gt=1)


def test_inspect_nested_annotated_keeps_both_layers():
    annotation = Annotated[
        Mapped[Annotated[int, Meta(ge=0)]],
        Meta(lt=10, title="n"),
    ]
    info = mi.type_info(_box(annotation))
    assert info.fields[0].type == mi.Metadata(mi.IntType(ge=0, lt=10), {"title": "n"})


def test_nested_annotated_constraints_are_enforced(proto):
    cls = _box(Annotated[Mapped[Annotated[int, Meta(ge=0)]], Meta(lt=10)])
    assert _load(proto, {"value": 5}, cls).value == 5
    with pytest.raises(ValidationError):
        _load(proto, {"value": -1}, cls)
    with pytest.raises(ValidationError):
        _load(proto, {"value": 10}, cls)


def test_conflicting_nested_meta_is_rejected():
    annotation = Annotated[Mapped[Annotated[int, Meta(gt=1)]], Meta(gt=2)]
    cls = _box(annotation)
    with pytest.raises(TypeError, match="Multiple `Meta` annotations"):
        mi.type_info(cls)
    with pytest.raises(TypeError, match="Multiple `Meta` annotations"):
        msgspec.json.Decoder(cls)


def test_schema_uses_the_inner_type():
    cls = _box(Mapped[str])
    schema = msgspec.json.schema(cls)
    assert schema["$defs"]["Box"]["properties"]["value"] == {"type": "string"}
    assert schema["$defs"]["Box"]["required"] == ["value"]


def test_schema_rejects_foreign_mapped():
    cls = _box(OtherMapped[str])
    with pytest.raises(TypeError, match="custom type"):
        msgspec.json.schema(cls)


def test_decode_encode_and_convert_plain_mapped(proto):
    cls = make_dataclass(
        "Person",
        [
            ("name", Mapped[str]),
            ("age", Mapped[int], field(default=0)),
            ("tags", Mapped[list[str]], field(default_factory=list)),
            ("nick", Mapped[str | None], field(default=None)),
        ],
    )
    obj = _load(proto, {"name": "ada"}, cls)
    assert obj.name == "ada"
    assert obj.age == 0
    assert obj.tags == []
    assert obj.nick is None
    obj.tags.append("x")
    again = _load(proto, {"name": "ada"}, cls)
    assert again.tags == []

    explicit = _load(proto, {"name": "ada", "nick": None, "age": 3}, cls)
    assert explicit.nick is None
    assert explicit.age == 3
    assert proto.decode(proto.encode(explicit), type=cls) == explicit

    converted = msgspec.convert({"name": "bea", "age": 2}, type=cls)
    assert converted.name == "bea"
    assert converted.age == 2

    class Source:
        name = "cy"
        age = 4
        tags = ["a"]
        nick = "c"

    from_attr = msgspec.convert(Source(), type=cls, from_attributes=True)
    assert (from_attr.name, from_attr.age, from_attr.tags, from_attr.nick) == (
        "cy",
        4,
        ["a"],
        "c",
    )


def test_strict_applies_to_the_inner_type(proto):
    cls = _box(Mapped[int])
    with pytest.raises(ValidationError, match="Expected `int`, got `str`"):
        _load(proto, {"value": "1"}, cls)
    assert _load(proto, {"value": "1"}, cls, strict=False).value == 1


def test_optional_union_and_required_field(proto):
    cls = make_dataclass(
        "Row",
        [("name", Mapped[str]), ("nick", Mapped[str | None])],
    )
    assert _load(proto, {"name": "ada", "nick": None}, cls).nick is None
    with pytest.raises(ValidationError, match="required field `name`"):
        _load(proto, {"nick": "a"}, cls)
    with pytest.raises(ValidationError, match="required field `nick`"):
        _load(proto, {"name": "ada"}, cls)


def test_init_false_without_default_stays_required(proto):
    cls = make_dataclass(
        "Row",
        [("id", Mapped[int], field(init=False)), ("name", Mapped[str])],
    )
    with pytest.raises(ValidationError, match="required field `id`"):
        _load(proto, {"name": "ada"}, cls)
    obj = _load(proto, {"id": 7, "name": "ada"}, cls)
    assert obj.id == 7 and obj.name == "ada"


def test_foreign_mapped_stays_a_custom_type(proto):
    cls = _box(OtherMapped[str])
    with pytest.raises(ValidationError, match="Mapped"):
        _load(proto, {"value": "ada"}, cls)


def test_mapped_instance_tracks_assigned_fields(proto):
    cls = make_dataclass(
        "Row",
        [
            ("name", Mapped[str]),
            ("age", Mapped[int], field(default=1)),
            ("tags", Mapped[list[str]], field(default_factory=list)),
        ],
    )
    mapper = _Mapper()
    manager = _bind(cls, mapper)

    obj = _load(proto, {"name": "ada"}, cls)
    assert manager.setups == 1
    assert mapper.calls == 1
    assert mapper.configured is True
    assert obj.name == "ada"
    assert obj.age == 1
    assert obj.tags == []
    assert obj._sa_instance_state["name"] == "ada"

    _load(proto, {"name": "bea"}, cls)
    assert mapper.calls == 1

    with pytest.raises(ValidationError, match="required field `name`"):
        _load(proto, {"age": 4}, cls)
    assert manager.setups == 3


def test_mapped_convert_dict_and_attributes():
    cls = make_dataclass(
        "Row",
        [
            ("name", Mapped[str]),
            ("age", Mapped[int], field(default=1)),
        ],
    )
    manager = _bind(cls, _Mapper())

    from_dict = msgspec.convert({"name": "ada"}, type=cls)
    assert from_dict.name == "ada"
    assert from_dict.age == 1

    class Source:
        name = "bea"

    from_attr = msgspec.convert(Source(), type=cls, from_attributes=True)
    assert from_attr.name == "bea"
    assert from_attr.age == 1
    assert manager.setups == 2

    class Empty:
        pass

    with pytest.raises(ValidationError, match="required field `name`"):
        msgspec.convert(Empty(), type=cls, from_attributes=True)
    with pytest.raises(ValidationError, match="required field `name`"):
        msgspec.convert({}, type=cls)


def test_configure_failure_is_not_cached(proto):
    cls = make_dataclass("Row", [("name", Mapped[str])])
    mapper = _Mapper()
    mapper.error = RuntimeError("configure failed")
    manager = _bind(cls, mapper)

    with pytest.raises(RuntimeError, match="configure failed"):
        _load(proto, {"name": "ada"}, cls)
    assert mapper.calls == 1
    assert manager.setups == 0

    mapper.error = None
    mapper.configured = False
    obj = _load(proto, {"name": "ada"}, cls)
    assert obj.name == "ada"
    assert mapper.calls == 2
    assert manager.setups == 1


def test_unmapped_manager_still_sets_up_the_instance(proto):
    cls = make_dataclass("Row", [("name", str, field(default="x"))])
    manager = _bind(cls, mapper=None, is_mapped=False)
    obj = _load(proto, {}, cls)
    assert obj.name == "x"
    assert manager.setups == 1


def test_manager_attached_after_the_type_is_cached(proto):
    cls = make_dataclass(
        "Late",
        [("name", str), ("age", int, field(default=1))],
    )
    # Cache the dataclass before it is mapped.
    assert _load(proto, {"name": "early"}, cls).name == "early"
    mapper = _Mapper()
    manager = _bind(cls, mapper)
    obj = _load(proto, {"name": "late"}, cls)
    assert obj.name == "late"
    assert obj.age == 1
    assert manager.setups == 1
    assert mapper.calls == 1
    assert obj._sa_instance_state["name"] == "late"


def test_manager_removed_after_the_type_is_cached(proto):
    cls = make_dataclass(
        "Row",
        [("name", str), ("age", int, field(default=1))],
    )
    manager = _bind(cls, _Mapper())
    first = _load(proto, {"name": "a"}, cls)
    assert first.name == "a"
    assert first.age == 1
    assert manager.setups == 1

    for name in cls.__dataclass_fields__:
        delattr(cls, name)
    del cls._sa_class_manager

    plain = _load(proto, {"name": "b"}, cls)
    assert plain.name == "b"
    assert plain.age == 1
    assert not hasattr(plain, "_sa_instance_state")

    manager = _bind(cls, _Mapper())
    again = _load(proto, {"name": "c"}, cls)
    assert again.name == "c"
    assert again.age == 1
    assert manager.setups == 1


def test_dummy_manager_does_not_enter_the_mapped_path(proto):
    cls = make_dataclass("Plain", [("name", str)])
    cls._sa_class_manager = object()
    obj = _load(proto, {"name": "ada"}, cls)
    assert obj.name == "ada"
    assert not hasattr(obj, "_sa_instance_state")

    other = make_dataclass("Other", [("name", str)])
    calls = []

    class Manager:
        class_ = other

        def setup_instance(self, obj):
            calls.append(obj)

    cls2 = make_dataclass("Plain2", [("name", str, field(default="z"))])
    cls2._sa_class_manager = Manager()
    obj2 = _load(proto, {}, cls2)
    assert obj2.name == "z"
    assert calls == []


def test_wide_mapped_model_uses_heap_assignment_mask(proto):
    fields = [("name", str)]
    fields.extend((f"f{i}", int, field(default=i)) for i in range(70))
    cls = make_dataclass("Wide", fields)
    manager = _bind(cls, _Mapper())

    with pytest.raises(ValidationError, match="required field `name`"):
        _load(proto, {"f3": 9}, cls)

    obj = _load(proto, {"name": "ada", "f3": 9}, cls)
    assert obj.name == "ada"
    assert obj.f3 == 9
    assert obj.f0 == 0
    assert obj.f69 == 69
    assert manager.setups == 2


def test_real_sqlalchemy_mapped_dataclass():
    pytest.importorskip("sqlalchemy", minversion="2.0")
    from sqlalchemy.orm import (
        DeclarativeBase,
        DeclarativeBaseNoMeta,
        Mapped,
        MappedAsDataclass,
        mapped_column,
    )

    def check(base_cls):
        class Base(MappedAsDataclass, base_cls):
            pass

        class User(Base):
            __tablename__ = "user"
            id: Mapped[int] = mapped_column(init=False, primary_key=True)
            name: Mapped[str]
            qty: Mapped[int] = mapped_column(default=1)
            note: Mapped[str | None] = mapped_column(default=None)

        id_field = User.__dataclass_fields__["id"]
        id_has_default = (
            id_field.default is not MISSING or id_field.default_factory is not MISSING
        )
        present = b'{"id":1,"name":"ada"}' if not id_has_default else b'{"name":"ada"}'

        info = mi.type_info(User)
        kinds = {item.name: type(item.type) for item in info.fields}
        assert kinds["name"] is mi.StrType
        assert kinds["id"] is mi.IntType
        assert kinds["qty"] is mi.IntType

        schema = msgspec.json.schema(User)
        props = schema["$defs"]["User"]["properties"]
        assert props["name"]["type"] == "string"
        assert props["qty"]["type"] == "integer"
        assert "name" in schema["$defs"]["User"]["required"]

        # Touch the manager, not ``User.__mapper__``: the latter configures
        # the mapper, and this decode is the first use of the class.
        mapper = User._sa_class_manager.mapper
        calls = {"n": 0}
        original = mapper._check_configure

        def counting():
            calls["n"] += 1
            return original()

        def fail_configure():
            raise RuntimeError("configure failed")

        mapper._check_configure = counting
        mapper.configured = False
        try:
            early = msgspec.json.decode(present, type=User)
            assert calls["n"] >= 1
            assert early.name == "ada"
            assert early._sa_instance_state is not None
            if id_has_default:
                expected = None if id_field.default is MISSING else id_field.default
                if id_field.default_factory is not MISSING:
                    expected = id_field.default_factory()
                assert early.id == expected
            else:
                assert early.id == 1
            assert early.qty == 1
            assert early.note is None

            explicit = msgspec.json.decode(
                b'{"id":7,"name":"bea","qty":4,"note":null}',
                type=User,
            )
            assert (explicit.id, explicit.name, explicit.qty, explicit.note) == (
                7,
                "bea",
                4,
                None,
            )
            again = msgspec.json.decode(msgspec.json.encode(explicit), type=User)
            assert (again.id, again.name, again.qty, again.note) == (
                explicit.id,
                explicit.name,
                explicit.qty,
                explicit.note,
            )
            packed = msgspec.msgpack.encode(
                {"id": 8, "name": "cy", "qty": 2, "note": "n"}
            )
            from_pack = msgspec.msgpack.decode(packed, type=User)
            assert (from_pack.id, from_pack.name, from_pack.qty, from_pack.note) == (
                8,
                "cy",
                2,
                "n",
            )

            payload = {"name": "dee", "note": "hi"}
            if not id_has_default:
                payload["id"] = 3
            from_dict = msgspec.convert(payload, type=User)
            assert from_dict.name == "dee"
            assert from_dict.qty == 1
            assert from_dict.note == "hi"
            assert from_dict._sa_instance_state is not None

            class Source:
                name = "ed"
                qty = 6
                note = None

            if not id_has_default:
                Source.id = 4
            from_attr = msgspec.convert(Source(), type=User, from_attributes=True)
            assert (from_attr.name, from_attr.qty, from_attr.note) == ("ed", 6, None)
            assert from_attr._sa_instance_state is not None

            with pytest.raises(
                ValidationError,
                match="required field `id`"
                if not id_has_default
                else "required field `name`",
            ):
                msgspec.json.decode(b"{}", type=User)

            if not id_has_default:
                with pytest.raises(ValidationError, match="required field `id`"):
                    msgspec.json.decode(b'{"name":"ada"}', type=User)
                with pytest.raises(ValidationError, match="required field `name`"):
                    msgspec.json.decode(b'{"id":1}', type=User)

            mapper._check_configure = fail_configure
            mapper.configured = False
            with pytest.raises(RuntimeError, match="configure failed"):
                msgspec.json.decode(present, type=User)

            mapper._check_configure = original
            mapper.configured = False
            recovered = msgspec.json.decode(present.replace(b"ada", b"fae"), type=User)
            assert recovered.name == "fae"
            assert recovered._sa_instance_state is not None
        finally:
            mapper._check_configure = original

    check(DeclarativeBase)
    check(DeclarativeBaseNoMeta)
