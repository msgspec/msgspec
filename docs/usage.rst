Usage
=====

``msgspec`` supports multiple serialization protocols, accessed through
separate submodules:

- ``msgspec.json`` (JSON_)
- ``msgspec.msgpack`` (MessagePack_)
- ``msgspec.yaml`` (YAML_)
- ``msgspec.toml`` (TOML_)

Each supports a consistent interface, making it simple to switch between
protocols as needed.

Encoding
--------

Each submodule has an ``encode`` method for encoding Python objects using the
respective protocol.

.. code-block:: python

    >>> import msgspec

    >>> # Encode as JSON
    ... msgspec.json.encode({"hello": "world"})
    b'{"hello":"world"}'

    >>> # Encode as msgpack
    ... msgspec.msgpack.encode({"hello": "world"})
    b'\x81\xa5hello\xa5world'

Note that if you're making multiple calls to ``encode``, it's more efficient to
create an ``Encoder`` once and use the ``Encoder.encode`` method instead.

.. code-block:: python

    >>> import msgspec

    >>> # Create a JSON encoder
    ... encoder = msgspec.json.Encoder()

    >>> # Encode as JSON using the encoder
    ... encoder.encode({"hello": "world"})
    b'{"hello":"world"}'

Decoding
--------

Each submodule has ``decode`` method for decoding messages using the respective
protocol.

.. code-block:: python

    >>> import msgspec

    >>> # Decode JSON
    ... msgspec.json.decode(b'{"hello":"world"}')
    {'hello': 'world'}

    >>> # Decode msgpack
    ... msgspec.msgpack.decode(b'\x81\xa5hello\xa5world')
    {'hello': 'world'}

Note that if you're making multiple calls to ``decode``, it's more efficient to
create a ``Decoder`` once and use the ``Decoder.decode`` method instead.

.. code-block:: python

    >>> import msgspec

    >>> # Create a JSON decoder
    ... decoder = msgspec.json.Decoder()

    >>> # Decode JSON using the decoder
    ... decoder.decode(b'{"hello":"world"}')
    {'hello': 'world'}

JSON input must be encoded as UTF-8 (see `RFC 8259
<https://datatracker.ietf.org/doc/html/rfc8259#section-8.1>`__). UTF-16 or
UTF-32 input and a leading byte order mark are rejected with a
``DecodeError``. If a JSON object contains the same key more than once, the
last value is used, but earlier values are still validated against the
expected type.

.. code-block:: python

    >>> msgspec.json.decode(b'{"x": 1, "x": 2}')
    {'x': 2}

.. _forbid-duplicate-keys:

Rejecting duplicate keys
~~~~~~~~~~~~~~~~~~~~~~~~

Pass ``forbid_duplicate_keys=True`` to `msgspec.json.decode` or
`msgspec.json.Decoder` to reject any JSON object that repeats a member name
with a ``ValidationError``. The option is available for JSON only.

.. code-block:: python

    >>> msgspec.json.decode(b'{"x": 1, "x": 2}', forbid_duplicate_keys=True)
    Traceback (most recent call last):
      File "<stdin>", line 1, in <module>
    msgspec.ValidationError: Object contains duplicate key `x`

Names are compared as decoded JSON strings: escapes are processed first, and
the comparison happens before a name is converted to a typed key or matched to
a field. So ``"a"`` and ``"\u0061"`` are the same name, while ``"0"`` and
``"-0"`` are different names even when decoding into ``dict[int, int]`` (the
decoded dict then has a single key, as without the option). Equal names stay
duplicates even when the converted keys would compare unequal, as for
``"NaN"`` keys of a ``dict[float, int]``.

Every object in the message is checked, including the values of ignored or
unknown fields and values decoded as `msgspec.Raw`. The error message names
the repeated member as decoded, and the path points at the object containing
it. The path keeps msgspec's usual format for decoded values: ``.name`` for
known fields (using the encoded name of renamed fields) and ``[...]`` for
``dict`` values. Members that the decoder skips are shown as quoted
subscripts instead, for example ``$['a.b'][0]``: the values of ignored or
unknown fields, the contents of `msgspec.Raw` values, and the members a tagged
``Struct`` union scans before its tag (see below), even those that turn out to
be known fields of the selected type. Bytes in those names that aren't valid
UTF-8 are shown as escaped surrogates (``'\udcff'``).

**Error precedence.** A repeated name is refused as soon as it has been read:
before its ``:`` separator, before the name is converted to a key or matched
to a field, and before its value is decoded or any ``dec_hook`` is called for
it. The decoder reports the first error it detects while reading the message
from start to end, so:

- a syntax error, type error, or ``dec_hook`` error in an earlier member
  (including a repeated name nested inside an earlier member's value) is
  reported instead of a later repeated name;
- a repeated name is reported instead of any error in its own value or later
  in the message, and instead of errors found when an object ends (missing
  required fields, length constraints, ``__post_init__``);
- this holds for objects of any width.

The rule is the same for ``dict``, ``TypedDict``, `msgspec.Struct`,
dataclasses, attrs types and `msgspec.Raw`. One case reads members out of
order: when decoding a tagged union of ``Struct`` types whose tag member is not
first in the object, the decoder first scans the members before the tag to
find it. That scan checks member names (including those inside the scanned
values) but not value types, so a repeated name before the tag is reported
instead of a type error in an earlier member.

Each member name is copied as it is read, so a later change to a writable
input buffer (for example by a ``dec_hook``) can't alter a name that has
already been recorded. This is not a snapshot of the input: bytes are read as
they are when the decoder reaches them, and a tagged union whose tag isn't the
first member reads the members before the tag a second time. Names are
tracked in a hash table keyed with Python's per-process randomized hash (the
one used for ``bytes``, see :envvar:`PYTHONHASHSEED`). If an object's names
collide unusually often, its tracking switches to a balanced tree, which bounds
the work for adversarial input at :math:`O(n \log n)` name comparisons for an
object with :math:`n` members. Tracking keeps a copy of the names of every
object currently being decoded. An object's lookup table is freed when the
object ends, while the name storage is reused for later objects and freed when
the decode call returns (for ``decode_lines``, after the last line), so it
stays at the size needed by the largest set of objects open at the same time.
With the option disabled (the default) decoding is unchanged.


.. _typed-decoding:

Typed Decoding
--------------

``msgspec`` optionally supports specifying the expected output types during
decoding. This serves a few purposes:

- Often serialized data has a fixed schema (e.g. a request handler in a REST
  api expects a certain JSON structure). Specifying the expected types allows
  ``msgspec`` to perform validation during decoding, with *no* added runtime
  cost.

- Python has a much richer type system than serialization protocols like JSON_
  or MessagePack_. Specifying the output types lets ``msgspec`` decode messages
  into types other than the defaults described above (e.g. decoding JSON
  objects into a :doc:`Struct <structs>` instead of the default `dict`).

- The `type annotations`_ used to describe the expected types are compatible
  with tools like mypy_ or pyright_, providing excellent editor integration.

``msgspec`` uses Python `type annotations`_ to describe the expected types. A
:doc:`wide variety of builtin types are supported <supported-types>`.

Here we define a user schema as a :doc:`Struct <structs>` type. We then pass
the type to ``decode`` via the ``type`` keyword argument:

.. code-block:: python

    >>> import msgspec

    >>> class User(msgspec.Struct):
    ...     name: str
    ...     groups: set[str] = set()
    ...     email: str | None = None

    >>> msgspec.json.decode(
    ...     b'{"name": "alice", "groups": ["admin", "engineering"]}',
    ...     type=User
    ... )
    User(name='alice', groups={'admin', 'engineering'}, email=None)

If a message doesn't match the expected type, an error is raised.

.. code-block:: python

    >>> msgspec.json.decode(
    ...     b'{"name": "bill", "groups": ["devops", 123]}',
    ...     type=User
    ... )
    Traceback (most recent call last):
      File "<stdin>", line 1, in <module>
    msgspec.ValidationError: Expected `str`, got `int` - at `$.groups[1]`

.. _strict-vs-lax:

"Strict" vs "Lax" Mode
~~~~~~~~~~~~~~~~~~~~~~

Unlike some other libraries (e.g. pydantic_), ``msgspec`` won't perform any
unsafe implicit conversion by default ("strict" mode). For example, if an
integer is specified and a string is provided instead, an error is raised
rather than attempting to cast the string to an int.

.. code-block:: python

    >>> msgspec.json.decode(b'[1, 2, "3"]', type=list[int])
    Traceback (most recent call last):
      File "<stdin>", line 1, in <module>
    msgspec.ValidationError: Expected `int`, got `str` - at `$[2]`

For cases where you'd like a more lax set of conversion rules, you can pass
``strict=False`` to any ``decode`` function or ``Decoder`` class ("lax" mode).
See :doc:`supported-types` for information on how this affects individual
types.

.. code-block:: python

    >>> msgspec.json.decode(b'[1, 2, "3"]', type=list[int], strict=False)
    [1, 2, 3]

.. _to-builtins-vs-asdict:

Converting to and from Builtin Types
------------------------------------

In some cases, ``msgspec`` only needs to process part of a message, and the
rest is handled by another library. For these situations, `msgspec.to_builtins`
and `msgspec.convert` convert between high-level types and plain builtin types
(`dict`, `list`, `str`, `int`, ...) without going through an encoded
representation.

- `msgspec.to_builtins` is the "encoding" half. It applies the same semantics
  as `msgspec.json.encode` / `msgspec.msgpack.encode` - just with builtin
  Python types as the output rather than an encoded byte string. This
  includes:

  - Struct-level settings: ``rename``, :ref:`omit_defaults`, ``array_like``,
    and ``tag`` for :ref:`tagged unions <struct-tagged-unions>`.
  - Omission of :ref:`UNSET <unset-type>` fields.
  - Recursive expansion of nested `msgspec.Struct`, `dataclasses.dataclass`,
    attrs_, `typing.TypedDict`, and `typing.NamedTuple` values.
  - Value-level conversions of types that don't map directly to builtin
    types: `bytes` / `bytearray` / `memoryview` to base64 string,
    `datetime.datetime` / `datetime.date` / `datetime.time` /
    `datetime.timedelta` to ISO 8601 string, `uuid.UUID` and
    `decimal.Decimal` to string, `set` / `frozenset` to `list`,
    ``frozendict`` to `dict`, `enum.Enum` to its member value.
  - Optional ``enc_hook``, ``str_keys``, ``order``, and ``builtin_types``
    kwargs for tuning the output to the wrapping protocol.

- `msgspec.convert` is the "decoding" half: it takes builtin types and
  validates them against a schema, producing high-level types.

.. code-block:: python

    >>> import msgspec

    >>> class User(msgspec.Struct, omit_defaults=True):
    ...     name: str
    ...     groups: set[str] = set()
    ...     email: str | None = None

    >>> alice = User("alice")

    >>> # to_builtins applies omit_defaults and expands nested types
    ... msgspec.to_builtins(alice)
    {'name': 'alice'}

    >>> # convert is the inverse operation
    ... msgspec.convert({"name": "bill", "groups": ["devops"]}, User)
    User(name='bill', groups={'devops'}, email=None)

See :doc:`converters` for a more detailed guide, including how to use these
functions to add ``msgspec`` support for additional serialization protocols.

Note that `msgspec.structs.asdict` and `msgspec.structs.astuple` are *not*
equivalent to `msgspec.to_builtins`. They are modeled on
`dataclasses.asdict` / `dataclasses.astuple`: a one-to-one conversion of a
single struct instance to a `dict` or `tuple`, using the raw attribute names.

None of the semantics listed above apply. Every field is included regardless
of ``omit_defaults`` or `msgspec.UNSET`, ``rename`` and ``tag`` are ignored,
nested `msgspec.Struct` / `dataclasses.dataclass` / attrs_ values are left
as-is, and value-level types (`bytes`, `datetime.datetime`, `uuid.UUID`,
`decimal.Decimal`, `enum.Enum`, ...) are not converted.

Prefer `msgspec.to_builtins` when the output is intended for serialization.


.. _JSON: https://json.org
.. _MessagePack: https://msgpack.org
.. _YAML: https://yaml.org
.. _TOML: https://toml.io/en/
.. _type annotations: https://docs.python.org/3/library/typing.html
.. _pydantic: https://pydantic.dev/docs/validation/latest/get-started/
.. _mypy: https://mypy.readthedocs.io/en/stable/
.. _pyright: https://github.com/microsoft/pyright
.. _attrs: https://www.attrs.org/en/stable/index.html
