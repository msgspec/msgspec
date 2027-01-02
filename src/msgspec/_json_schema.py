from __future__ import annotations

import re
import textwrap
from collections.abc import Callable, Iterable
from typing import Any, Final

from . import inspect as mi, to_builtins
from ._core import _schema_default  # type: ignore[import-not-found]

__all__ = ("schema", "schema_components")

_REF_TEMPLATE: Final = "#/$defs/{name}"


def schema(
    type: Any,
    *,
    schema_hook: Callable[[type], dict[str, Any]] | None = None,
    enc_hook: Callable[[Any], Any] | None = None,
    ref_template: str = _REF_TEMPLATE,
    validate_for_decode: bool = True,
) -> dict[str, Any]:
    """Generate a JSON Schema for a given type.

    Any schemas for (potentially) shared components are extracted and stored in
    a top-level ``"$defs"`` field.

    If you want to generate schemas for multiple types, or to have more control
    over the generated schema you may want to use ``schema_components`` instead.

    Parameters
    ----------
    type : type
        The type to generate the schema for.
    schema_hook : callable, optional
        An optional callback to use for generating JSON schemas of custom
        types. Will be called with the custom type, and should return a dict
        representation of the JSON schema for that type.
    enc_hook : callable, optional
        An optional callback to convert unsupported objects in field defaults
        to JSON-compatible values. It follows the same contract as the
        ``enc_hook`` argument to `msgspec.to_builtins`.
    ref_template : str, optional
        A template to use when generating ``"$ref"`` fields. This template is
        formatted with the type name as ``template.format(name=name)``. This
        can be useful if you intend to store the ``components`` mapping
        somewhere other than a top-level ``"$defs"`` field. For example, you
        might use ``ref_template="#/components/{name}"`` if generating an
        OpenAPI schema.
    validate_for_decode : bool, optional
        Whether to validate that ``type`` is supported by the JSON decoder.
        Raise :exc:`TypeError` otherwise. Defaults to ``True``. Set to
        ``False`` to generate a schema for a type that can be encoded but not
        decoded (e.g. ``str | bytes``). Note that this only validates support
        statically, so false negatives are possible; ``dec_hook`` and other
        runtime behaviour can change whether a type actually decodes.

    Returns
    -------
    schema : dict
        The generated JSON Schema.

    See Also
    --------
    schema_components
    """
    (out,), components = schema_components(
        (type,),
        schema_hook=schema_hook,
        enc_hook=enc_hook,
        ref_template=ref_template,
        validate_for_decode=validate_for_decode,
    )
    if components:
        out["$defs"] = components
    return out


def schema_components(
    types: Iterable[Any],
    *,
    schema_hook: Callable[[type], dict[str, Any]] | None = None,
    enc_hook: Callable[[Any], Any] | None = None,
    ref_template: str = _REF_TEMPLATE,
    validate_for_decode: bool = True,
) -> tuple[tuple[dict[str, Any], ...], dict[str, Any]]:
    """Generate JSON Schemas for one or more types.

    Any schemas for (potentially) shared components are extracted and returned
    in a separate ``components`` dict.

    Parameters
    ----------
    types : Iterable[type]
        An iterable of one or more types to generate schemas for.
    schema_hook : callable, optional
        An optional callback to use for generating JSON schemas of custom
        types. Will be called with the custom type, and should return a dict
        representation of the JSON schema for that type.
    enc_hook : callable, optional
        An optional callback to convert unsupported objects in field defaults
        to JSON-compatible values. It follows the same contract as the
        ``enc_hook`` argument to `msgspec.to_builtins`.
    ref_template : str, optional
        A template to use when generating ``"$ref"`` fields. This template is
        formatted with the type name as ``template.format(name=name)``. This
        can be useful if you intend to store the ``components`` mapping
        somewhere other than a top-level ``"$defs"`` field. For example, you
        might use ``ref_template="#/components/{name}"`` if generating an
        OpenAPI schema.
    validate_for_decode : bool, optional
        Whether to validate that ``types`` are supported by the JSON decoder.
        Raise :exc:`TypeError` otherwise. Defaults to ``True``. Set to
        ``False`` to generate schemas for types that can be encoded but not
        decoded (e.g. ``str | bytes``). Note that this only validates support
        statically, so false negatives are possible; ``dec_hook`` and other
        runtime behaviour can change whether a type actually decodes.

    Returns
    -------
    schemas : tuple[dict]
        A tuple of JSON Schemas, one for each type in ``types``.
    components : dict
        A mapping of name to schema for any shared components used by
        ``schemas``.

    See Also
    --------
    schema
    """
    type_infos = mi.multi_type_info(
        types, validate_for_decode="json" if validate_for_decode is True else False
    )

    component_types = _collect_component_types(type_infos)

    name_map = _build_name_map(component_types)

    gen = _SchemaGenerator(name_map, schema_hook, ref_template, enc_hook=enc_hook)

    schemas = tuple(gen.to_schema(t) for t in type_infos)

    components = {
        name_map[cls]: gen.to_schema(t, False) for cls, t in component_types.items()
    }
    return schemas, components


def _collect_component_types(type_infos: Iterable[mi.Type]) -> dict[Any, mi.Type]:
    """Find all types in the type tree that are "nameable" and worthy of being
    extracted out into a shared top-level components mapping.

    Currently this looks for Struct, Dataclass, NamedTuple, TypedDict, and Enum
    types.
    """
    components = {}

    def collect(t):
        if isinstance(
            t, (mi.StructType, mi.TypedDictType, mi.DataclassType, mi.NamedTupleType)
        ):
            if t.cls not in components:
                components[t.cls] = t
                for f in t.fields:
                    collect(f.type)
        elif isinstance(t, mi.EnumType):
            components[t.cls] = t
        elif isinstance(t, mi.Metadata):
            collect(t.type)
        elif isinstance(t, mi.CollectionType):
            collect(t.item_type)
        elif isinstance(t, mi.TupleType):
            for st in t.item_types:
                collect(st)
        elif isinstance(t, (mi.DictType, mi.FrozenDictType)):
            collect(t.key_type)
            collect(t.value_type)
        elif isinstance(t, mi.UnionType):
            for st in t.types:
                collect(st)

    for t in type_infos:
        collect(t)

    return components


def _type_repr(obj):
    return obj.__name__ if isinstance(obj, type) else repr(obj)


def _get_class_name(cls: Any) -> str:
    if hasattr(cls, "__origin__"):
        name = cls.__origin__.__name__
        args = ", ".join(_type_repr(a) for a in cls.__args__)
        return f"{name}[{args}]"
    return cls.__name__


def _get_doc(t: mi.Type) -> str:
    assert hasattr(t, "cls")
    cls = getattr(t.cls, "__origin__", t.cls)
    doc = getattr(cls, "__doc__", "")
    if not doc:
        return ""
    doc = textwrap.dedent(doc).expandtabs()
    lines = doc.split("\n")
    margin = None
    for i, line in enumerate(lines):
        content = line.lstrip(" ")
        if content and content[0].isspace():
            # Other leading whitespace differs across Python versions.
            from inspect import cleandoc

            doc = cleandoc(doc)
            break
        if i == 0:
            lines[0] = content
        elif content:
            indent = len(line) - len(content)
            if margin is None or indent < margin:
                margin = indent
    else:
        if margin:
            for i in range(1, len(lines)):
                lines[i] = lines[i][margin:]
        while lines and not lines[-1]:
            lines.pop()
        while lines and not lines[0]:
            lines.pop(0)
        doc = "\n".join(lines)
    if isinstance(t, mi.EnumType):
        if doc == "An enumeration.":
            return ""
    elif isinstance(t, (mi.NamedTupleType, mi.DataclassType)):
        if doc.startswith(f"{cls.__name__}(") and doc.endswith(")"):
            return ""
    return doc


def _int_key_name(value: Any) -> Any:
    if isinstance(value, int) and not isinstance(value, bool):
        # Use the stored integer, as the JSON encoder does for keys.
        return int.__repr__(value)
    return value


def _build_name_map(component_types: dict[Any, mi.Type]) -> dict[Any, str]:
    """A mapping from nameable subcomponents to a generated name.

    The generated name is usually a normalized version of the class name. In
    the case of conflicts, the name will be expanded to also include the full
    import path.
    """

    def normalize(name):
        return re.sub(r"[^a-zA-Z0-9.\-_]", "_", name)

    def fullname(cls):
        return normalize(f"{cls.__module__}.{cls.__qualname__}")

    short_names = {cls: normalize(_get_class_name(cls)) for cls in component_types}
    counts: dict[str, int] = {}
    for name in short_names.values():
        counts[name] = counts.get(name, 0) + 1
    preferred = {
        cls: fullname(cls) if counts[name] > 1 else name
        for cls, name in short_names.items()
    }
    # Distinct classes created by a factory can share a full import path.
    # Reserve preferred names before adding suffixes, so generated names cannot
    # displace another component.
    reserved = set(preferred.values())
    used = set()
    names = {}
    for cls, name in preferred.items():
        candidate = name
        suffix = 2
        if candidate in used:
            while True:
                candidate = f"{name}_{suffix}"
                suffix += 1
                if candidate not in used and candidate not in reserved:
                    break
        names[cls] = candidate
        used.add(candidate)
    return names


def _unwrap_metadata(t: mi.Type) -> mi.Type:
    while isinstance(t, mi.Metadata):
        t = t.type
    return t


def _get_union_tag_field(structs: list[mi.StructType]) -> str | None:
    """The field that tells the object-like structs of a union apart, if any.

    Mirrors the rules decoders enforce for unions of multiple structs:
    all of them must be tagged, share one ``tag_field``, and have unique tags of
    a single type. Unions that break these rules can only be reached when
    decoder validation is disabled via ``validate_for_decode=False``. a
    ``discriminator`` would misdescribe these
    """
    if len(structs) < 2:
        return None
    tags = {s.tag for s in structs}
    tag_fields = {s.tag_field for s in structs}
    if (
        None in tags
        or len(tags) != len(structs)
        or len(tag_fields) != 1
        or len({isinstance(tag, str) for tag in tags}) != 1
    ):
        return None
    return tag_fields.pop()


def _is_string_key_type(t: mi.Type) -> bool:
    while isinstance(t, mi.Metadata):
        t = t.type
    if isinstance(t, mi.StrType):
        return True
    if isinstance(t, mi.LiteralType):
        return all(isinstance(value, str) for value in t.values)
    if isinstance(t, mi.EnumType):
        return all(
            isinstance(member.value, str) for member in t.cls.__members__.values()
        )
    if isinstance(t, mi.UnionType):
        return all(_is_string_key_type(subtype) for subtype in t.types)
    return False


class _SchemaGenerator:
    def __init__(
        self,
        name_map: dict[Any, str],
        schema_hook: Callable[[type], dict[str, Any]] | None = None,
        ref_template: str = "#/$defs/{name}",
        *,
        enc_hook: Callable[[Any], Any] | None = None,
    ):
        self.name_map = name_map
        self.schema_hook = schema_hook
        self.enc_hook = enc_hook
        self.ref_template = ref_template

    def to_schema(self, t: mi.Type, check_ref: bool = True) -> dict[str, Any]:
        """Converts a Type to a json-schema."""
        schema: dict[str, Any] = {}

        while isinstance(t, mi.Metadata):
            schema = mi._merge_json(schema, t.extra_json_schema)
            t = t.type

        if check_ref and hasattr(t, "cls"):
            if (name := self.name_map.get(t.cls)) is not None:
                schema["$ref"] = self.ref_template.format(name=name)
                return schema

        if isinstance(t, (mi.AnyType, mi.RawType)):
            pass
        elif isinstance(t, mi.NoneType):
            schema["type"] = "null"
        elif isinstance(t, mi.BoolType):
            schema["type"] = "boolean"
        elif isinstance(t, (mi.IntType, mi.FloatType)):
            schema["type"] = "integer" if isinstance(t, mi.IntType) else "number"
            if t.ge is not None:
                schema["minimum"] = t.ge
            if t.gt is not None:
                schema["exclusiveMinimum"] = t.gt
            if t.le is not None:
                schema["maximum"] = t.le
            if t.lt is not None:
                schema["exclusiveMaximum"] = t.lt
            if t.multiple_of is not None:
                schema["multipleOf"] = t.multiple_of
        elif isinstance(t, mi.StrType):
            schema["type"] = "string"
            if t.max_length is not None:
                schema["maxLength"] = t.max_length
            if t.min_length is not None:
                schema["minLength"] = t.min_length
            if t.pattern is not None:
                schema["pattern"] = t.pattern
        elif isinstance(t, (mi.BytesType, mi.ByteArrayType, mi.MemoryViewType)):
            schema["type"] = "string"
            schema["contentEncoding"] = "base64"
            if t.max_length is not None:
                schema["maxLength"] = 4 * ((t.max_length + 2) // 3)
            if t.min_length is not None:
                schema["minLength"] = 4 * ((t.min_length + 2) // 3)
        elif isinstance(t, mi.DateTimeType):
            schema["type"] = "string"
            if t.tz is True:
                schema["format"] = "date-time"
        elif isinstance(t, mi.TimeType):
            schema["type"] = "string"
            if t.tz is True:
                schema["format"] = "time"
            elif t.tz is False:
                schema["format"] = "partial-time"
        elif isinstance(t, mi.DateType):
            schema["type"] = "string"
            schema["format"] = "date"
        elif isinstance(t, mi.TimeDeltaType):
            schema["type"] = "string"
            schema["format"] = "duration"
        elif isinstance(t, mi.UUIDType):
            schema["type"] = "string"
            schema["format"] = "uuid"
        elif isinstance(t, mi.DecimalType):
            schema["type"] = "string"
            schema["format"] = "decimal"
        elif isinstance(t, mi.CollectionType):
            schema["type"] = "array"
            if not isinstance(t.item_type, mi.AnyType):
                schema["items"] = self.to_schema(t.item_type)
            if t.max_length is not None:
                schema["maxItems"] = t.max_length
            if t.min_length is not None:
                schema["minItems"] = t.min_length
            if isinstance(t, (mi.SetType, mi.FrozenSetType)):
                schema["uniqueItems"] = True
        elif isinstance(t, mi.TupleType):
            schema["type"] = "array"
            schema["minItems"] = schema["maxItems"] = len(t.item_types)
            if t.item_types:
                schema["prefixItems"] = [self.to_schema(i) for i in t.item_types]
                schema["items"] = False
        elif isinstance(t, (mi.DictType, mi.FrozenDictType)):
            schema["type"] = "object"
            # If keys have schema metadata or constraints, include them as propertyNames
            if _is_string_key_type(t.key_type):
                property_names = self.to_schema(t.key_type)
                # Object property names are always strings, so omit the redundant type
                property_names.pop("type", None)
                if property_names:
                    schema["propertyNames"] = property_names
            elif isinstance(_unwrap_metadata(t.key_type), mi.IntType):
                property_names = {}
                key_meta = t.key_type
                while isinstance(key_meta, mi.Metadata):
                    property_names = mi._merge_json(
                        property_names, key_meta.extra_json_schema
                    )
                    key_meta = key_meta.type
                # Some regex engines match "$" before a final line terminator.
                if "pattern" not in property_names:
                    property_names["pattern"] = "^-?(0|[1-9][0-9]*)$"
                    invalid_chars = {"pattern": "[^0-9-]"}
                    if "not" not in property_names:
                        property_names["not"] = invalid_chars
                    elif "allOf" not in property_names:
                        property_names["allOf"] = [{"not": invalid_chars}]
                    else:
                        all_of = property_names["allOf"]
                        if isinstance(all_of, (list, tuple)) and all_of:
                            property_names["allOf"] = [*all_of, {"not": invalid_chars}]
                property_names.pop("type", None)
                if "const" in property_names:
                    property_names["const"] = _int_key_name(property_names["const"])
                for name in ("enum", "examples"):
                    values = property_names.get(name)
                    if isinstance(values, (list, tuple)):
                        property_names[name] = [_int_key_name(v) for v in values]
                schema["propertyNames"] = property_names
            if not isinstance(t.value_type, mi.AnyType):
                schema["additionalProperties"] = self.to_schema(t.value_type)
            if t.max_length is not None:
                schema["maxProperties"] = t.max_length
            if t.min_length is not None:
                schema["minProperties"] = t.min_length
        elif isinstance(t, mi.UnionType):
            # keyed by class, so a struct that's repeated with different
            # metadata is listed only once
            structs_by_cls: dict[Any, mi.StructType] = {}
            other = []
            none_member = None
            for subtype in t.types:
                real_type = _unwrap_metadata(subtype)
                if isinstance(real_type, mi.StructType) and not real_type.array_like:
                    structs_by_cls.setdefault(real_type.cls, real_type)
                elif isinstance(real_type, mi.NoneType):
                    none_member = subtype
                else:
                    other.append(subtype)
            structs = list(structs_by_cls.values())

            options = [self.to_schema(a) for a in other]
            struct_options = [self.to_schema(v) for v in structs]

            if (tag_field := _get_union_tag_field(structs)) is not None:
                mapping = {
                    v.tag: self.ref_template.format(name=self.name_map[v.cls])
                    for v in structs
                }
                struct_schema = {
                    "anyOf": struct_options,
                    "discriminator": {"propertyName": tag_field, "mapping": mapping},
                }
                if options:
                    options.append(struct_schema)
                    if none_member is not None:
                        options.append(self.to_schema(none_member))
                    schema["anyOf"] = options
                elif none_member is not None:
                    schema["anyOf"] = [struct_schema, self.to_schema(none_member)]
                else:
                    schema.update(struct_schema)
            else:
                # without a common tag there's nothing to discriminate on, so we must
                # list every struct
                options.extend(struct_options)
                if none_member is not None:
                    options.append(self.to_schema(none_member))
                schema["anyOf"] = options
        elif isinstance(t, mi.LiteralType):
            # `t.values` may mix types (e.g. `Literal[1, None]`), which a plain
            # `sorted` can't order; reuse the same type-aware sort as
            # `inspect.type_info` so the two entry points agree and neither
            # crashes.
            schema["enum"] = list(mi._sort_literal_args(t.values))
        elif isinstance(t, mi.EnumType):
            schema.setdefault("title", t.cls.__name__)
            if doc := _get_doc(t):
                schema.setdefault("description", doc)
            # Flag iteration omits zero and composite members. Deduplicate by
            # Enum member identity: aliases share a member even when their values
            # are large or unhashable.
            members = {id(member): member for member in t.cls.__members__.values()}
            values = [member.value for member in members.values()]
            try:
                schema["enum"] = sorted(values)
            except TypeError:
                # enums that can only be encoded may mix value types (e.g. `1`
                # and `"b"`), which a plain 'sorted' can't order. Fall back to
                # the same type-aware sort as used for 'Literal'.
                schema["enum"] = list(mi._sort_literal_args(values))
        elif isinstance(t, mi.StructType):
            schema.setdefault("title", _get_class_name(t.cls))
            if doc := _get_doc(t):
                schema.setdefault("description", doc)
            required = []
            names = []
            fields = []

            if t.tag_field is not None:
                required.append(t.tag_field)
                names.append(t.tag_field)
                fields.append({"enum": [t.tag]})

            for field in t.fields:
                field_schema = self.to_schema(field.type)
                if field.required:
                    required.append(field.encode_name)
                elif field.default is not mi.NODEFAULT:
                    field_schema["default"] = _schema_default(
                        field.default, self.enc_hook
                    )
                elif field.default_factory in (list, dict, set, bytearray):
                    field_schema["default"] = to_builtins(
                        field.default_factory(), str_keys=True
                    )
                names.append(field.encode_name)
                fields.append(field_schema)

            if t.array_like:
                n_trailing_defaults = 0
                for f in reversed(t.fields):
                    if f.required:
                        break
                    n_trailing_defaults += 1
                schema["type"] = "array"
                if fields:
                    schema["prefixItems"] = fields
                schema["minItems"] = len(fields) - n_trailing_defaults
                if t.forbid_unknown_fields:
                    schema["maxItems"] = len(fields)
            else:
                schema["type"] = "object"
                schema["properties"] = dict(zip(names, fields))
                schema["required"] = required
                if t.forbid_unknown_fields:
                    schema["additionalProperties"] = False
        elif isinstance(t, (mi.TypedDictType, mi.DataclassType, mi.NamedTupleType)):
            schema.setdefault("title", _get_class_name(t.cls))
            if doc := _get_doc(t):
                schema.setdefault("description", doc)
            names = []
            fields = []
            required = []
            for field in t.fields:
                field_schema = self.to_schema(field.type)
                if field.required:
                    required.append(field.encode_name)
                elif field.default is not mi.NODEFAULT:
                    field_schema["default"] = _schema_default(
                        field.default, self.enc_hook
                    )
                elif field.default_factory in (list, dict, set, bytearray):
                    field_schema["default"] = to_builtins(
                        field.default_factory(), str_keys=True
                    )
                names.append(field.encode_name)
                fields.append(field_schema)
            if isinstance(t, mi.NamedTupleType):
                schema["type"] = "array"
                if fields:
                    schema["prefixItems"] = fields
                schema["minItems"] = len(required)
                schema["maxItems"] = len(fields)
            else:
                schema["type"] = "object"
                schema["properties"] = dict(zip(names, fields))
                schema["required"] = required
        elif isinstance(t, mi.ExtType):
            raise TypeError("json-schema doesn't support msgpack Ext types")
        elif isinstance(t, mi.CustomType):
            if self.schema_hook is not None:
                try:
                    # An empty schema accepts any value.
                    schema = mi._merge_json(self.schema_hook(t.cls).copy(), schema)
                    return schema
                except NotImplementedError:
                    pass
            if not schema:
                raise TypeError(
                    "Generating JSON schema for custom types requires either:\n"
                    "- specifying a `schema_hook`\n"
                    "- annotating the type with `Meta(extra_json_schema=...)`\n"
                    "\n"
                    f"type {t.cls!r} is not supported"
                )
        else:
            # This should be unreachable
            raise TypeError(f"json-schema doesn't support type {t!r}")

        return schema
