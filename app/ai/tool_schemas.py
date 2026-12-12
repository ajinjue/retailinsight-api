"""Tool schemas generated from the Pydantic parameter models, and their decoder.

The API's strict mode (structured outputs) allows at most 24 optional parameters and 16 union
parameters across all strict tools of a request, none of minLength, maxLength, minimum,
maximum or maxItems, and a compiled grammar of limited (unpublished) size. The parameter
models have far more (every optional date range, filter value and dimension), so the schema
the model sees is a flat "wire" form of the same parameters (TD-043):

- Every property is listed as required. An optional parameter that is not used has a fixed
  empty value: "" for text, 0 for a whole number, [] for a list and "none" for a choice. A
  tool that is not strict may also leave such a parameter out, which means the same; leaving
  out a parameter the model requires is a ParameterError (STRICT_LEVEL is "D", TD-043).
- The metric and date-range objects are flattened into top-level fields (_GROUPS): metric and
  agg; start, end, preset and days; a_* and b_* for compare_periods. An optional date range
  is "not used" when all its fields are empty.
- A filter is {column, op, values}, values a list of strings. The decoder takes one value or a
  list from op (in, not_in and between take a list), and the value's kind from the column's
  type: integer and decimal columns get numbers, boolean columns true or false, and every
  other column keeps the text. Text that does not fit the column type is a ParameterError,
  never a dropped filter.
- Unsupported limits (lengths, ranges, list sizes) move into the descriptions; the Pydantic
  models still enforce them after decoding (app/analytics/registry.validate_arguments).

decode_arguments turns the wire form back into the canonical arguments the registry validates.
encode_arguments is its inverse, used by tests and evaluation: it refuses any value the wire
form cannot carry (an empty value that would be read back as "not used"), checked by decoding
what it encoded. Filter values come back as the text the model would send; their kind comes
from the column type only in decode_arguments.

Nothing here depends on a dataset except the column types passed to decode_arguments: column
names are free text, so the schemas, and with them the prompt cache and the API's compiled
grammar, are the same for every request. Which tools are sent as strict is a setting in
app/ai/tools.py (STRICT_LEVEL); every tool is decoded and validated the same way.
"""

from __future__ import annotations

import json
import math
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from anthropic.types.beta import BetaToolParam
from pydantic import BaseModel

from app.analytics.params import ParameterError

# Keywords the strict grammar accepts (checked by tests on every generated schema).
ALLOWED_KEYWORDS = frozenset(
    {"type", "properties", "required", "additionalProperties", "items", "enum", "description"}
)
NONE = "none"  # the "not used" value of an optional choice
LIST_OPS = frozenset({"in", "not_in", "between"})  # filter operators that take a list
_NUMERIC_TYPES = frozenset({"integer", "decimal"})
_SCALAR_TYPES = frozenset({"string", "integer", "number", "boolean"})

# Nested objects sent as top-level fields: parameter -> {field of the object: wire name}.
_GROUPS: Mapping[str, Mapping[str, str]] = {
    "metric": {"column": "metric", "agg": "agg"},
    "date_range": {"start": "start", "end": "end", "preset": "preset", "n": "days"},
    "period_a": {"start": "a_start", "end": "a_end", "preset": "a_preset", "n": "a_days"},
    "period_b": {"start": "b_start", "end": "b_end", "preset": "b_preset", "n": "b_days"},
}


class ToolEncodingError(ValueError):
    """A value the wire form cannot carry exactly (it would read back as something else)."""


def _wire_error(path: str, problem: str) -> ParameterError:
    # Field paths only, never values (they may be anything the model wrote).
    return ParameterError(f"Invalid parameters: {path or 'arguments'} {problem}.")


# ----- schema nodes -----


@dataclass(frozen=True)
class _Node(ABC):
    description: str

    @abstractmethod
    def schema(self) -> dict[str, Any]:
        """The wire JSON schema of this node."""

    @abstractmethod
    def empty(self) -> Any:
        """The wire value meaning "not used" when this node is optional."""

    @abstractmethod
    def encode(self, value: Any) -> Any:
        """The wire form of a canonical value."""

    @abstractmethod
    def decode(self, wire: Any, path: str) -> Any:
        """The canonical value of a wire value (ParameterError naming path if malformed)."""

    def is_empty(self, wire: Any) -> bool:
        """Whether wire is this node's "not used" value (choices compared without case)."""
        return _same(wire, self.empty())

    def _described(self, schema: dict[str, Any]) -> dict[str, Any]:
        if self.description:
            schema["description"] = self.description
        return schema


@dataclass(frozen=True)
class _Text(_Node):
    def schema(self) -> dict[str, Any]:
        return self._described({"type": "string"})

    def empty(self) -> Any:
        return ""

    def encode(self, value: Any) -> Any:
        return value

    def decode(self, wire: Any, path: str) -> Any:
        if not isinstance(wire, str):
            raise _wire_error(path, "must be text")
        return wire


@dataclass(frozen=True)
class _Whole(_Node):
    def schema(self) -> dict[str, Any]:
        return self._described({"type": "integer"})

    def empty(self) -> Any:
        return 0

    def encode(self, value: Any) -> Any:
        return value

    def decode(self, wire: Any, path: str) -> Any:
        if isinstance(wire, bool) or not isinstance(wire, int):
            raise _wire_error(path, "must be a whole number")
        return wire


@dataclass(frozen=True)
class _Flag(_Node):
    def schema(self) -> dict[str, Any]:
        return self._described({"type": "boolean"})

    def empty(self) -> Any:
        raise TypeError("an optional true/false parameter has no empty value")

    def encode(self, value: Any) -> Any:
        return value

    def decode(self, wire: Any, path: str) -> Any:
        if not isinstance(wire, bool):
            raise _wire_error(path, "must be true or false")
        return wire


@dataclass(frozen=True)
class _Choice(_Node):
    values: tuple[str, ...]

    def schema(self) -> dict[str, Any]:
        return self._described({"type": "string", "enum": list(self.values)})

    def empty(self) -> Any:
        return NONE

    def encode(self, value: Any) -> Any:
        return value

    def decode(self, wire: Any, path: str) -> Any:
        # Strict outputs do not guarantee the case of enum values (structured-outputs docs);
        # a tool that is not strict has no guarantee at all.
        if isinstance(wire, str):
            for choice in self.values:
                if choice.casefold() == wire.casefold():
                    return choice
        raise _wire_error(path, "is not one of the allowed values")


@dataclass(frozen=True)
class _List(_Node):
    item: _Node

    def schema(self) -> dict[str, Any]:
        return self._described({"type": "array", "items": self.item.schema()})

    def empty(self) -> Any:
        return []

    def encode(self, value: Any) -> Any:
        return [self.item.encode(v) for v in value]

    def decode(self, wire: Any, path: str) -> Any:
        if not isinstance(wire, list):
            raise _wire_error(path, "must be a list")
        return [self.item.decode(v, f"{path}.{i}") for i, v in enumerate(wire)]


@dataclass(frozen=True)
class _Values(_Node):
    """Filter values: one scalar or a list of them, sent as a list of strings."""

    def schema(self) -> dict[str, Any]:
        return self._described({"type": "array", "items": {"type": "string"}})

    def empty(self) -> Any:
        raise TypeError("filter values are never optional")

    def encode(self, value: Any) -> Any:
        return [_as_text(v) for v in (value if isinstance(value, list) else [value])]

    def decode(self, wire: Any, path: str) -> Any:
        if not isinstance(wire, list) or not all(isinstance(v, str) for v in wire):
            raise _wire_error(path, "must be a list of text values")
        return list(wire)


def _as_text(value: Any) -> str:
    """A filter value written as the model writes it: 12, 12.5, true, 2026-03-31."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return repr(value)
    return str(value)


def _typed(text: str, column_type: str | None, path: str) -> Any:
    """A filter value of the column's kind: numbers for integer and decimal columns, true or
    false for boolean ones, the text itself for every other (or an unknown) column."""
    if column_type in _NUMERIC_TYPES:
        try:
            return int(text)
        except ValueError:
            pass
        try:
            number = float(text)
        except ValueError:
            number = math.nan
        if not math.isfinite(number):
            raise _wire_error(path, f"must be a finite number for a {column_type} column")
        return number
    if column_type == "boolean":
        folded = text.strip().casefold()
        if folded not in ("true", "false"):
            raise _wire_error(path, "must be true or false for a boolean column")
        return folded == "true"
    return text


@dataclass(frozen=True)
class _Field:
    wire: str  # the property name the model sees
    name: str  # the canonical name
    node: _Node
    optional: bool  # may be None: its empty value means "not used"
    required: bool  # no default in the parameter model: it may not be left out


@dataclass(frozen=True)
class _Group:
    """A nested object of the parameter model sent as top-level fields."""

    name: str
    fields: tuple[_Field, ...]
    optional: bool
    required: bool


_Member = _Field | _Group


def _wire_fields(members: Sequence[_Member]) -> list[_Field]:
    out: list[_Field] = []
    for member in members:
        out.extend(member.fields if isinstance(member, _Group) else [member])
    return out


def _encode_field(f: _Field, value: Any) -> Any:
    return f.node.empty() if f.optional and value is None else f.node.encode(value)


def _at(path: str, name: str) -> str:
    return f"{path}.{name}" if path else name


def _decode_field(f: _Field, wire: Mapping[str, Any], path: str) -> Any:
    item = wire[f.wire]
    return None if f.optional and f.node.is_empty(item) else f.node.decode(item, _at(path, f.wire))


def _missing(path: str, fields: Sequence[_Field]) -> ParameterError:
    names = ", ".join(f.wire for f in fields)
    return _wire_error(_at(path, names), "is missing" if len(fields) == 1 else "are missing")


@dataclass(frozen=True)
class _Object(_Node):
    members: tuple[_Member, ...]

    def schema(self) -> dict[str, Any]:
        properties = {f.wire: f.node.schema() for f in _wire_fields(self.members)}
        return self._described(
            {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            }
        )

    def empty(self) -> Any:
        raise TypeError("an optional object must be flattened into a group (_GROUPS)")

    def encode(self, value: Any) -> Any:
        out: dict[str, Any] = {}
        for member in self.members:
            if isinstance(member, _Group):
                inner = value.get(member.name) or {}
                for f in member.fields:
                    out[f.wire] = _encode_field(f, inner.get(f.name))
            else:
                out[member.wire] = _encode_field(member, value.get(member.name))
        return out

    def decode(self, wire: Any, path: str) -> Any:
        """A tool that is not strict may leave fields out: a missing field that the parameter
        model does not require means "not used" (the model's default applies); a missing
        required field, an unknown field or a wrong type is a ParameterError."""
        if not isinstance(wire, Mapping):
            raise _wire_error(path, "must be an object")
        names = {f.wire for f in _wire_fields(self.members)}
        if any(key not in names for key in wire):
            raise _wire_error(path, "has unknown fields")
        absent = [
            m for m in self.members if isinstance(m, _Field) and m.required and m.wire not in wire
        ]
        if absent:
            raise _missing(path, absent)
        out: dict[str, Any] = {}
        for member in self.members:
            if isinstance(member, _Group):
                group = self._decode_group(member, wire, path)
                if group is not _LEFT_OUT:
                    out[member.name] = group
            elif member.wire in wire:
                out[member.name] = _decode_field(member, wire, path)
        return out

    @staticmethod
    def _decode_group(group: _Group, wire: Mapping[str, Any], path: str) -> Any:
        if not any(f.wire in wire for f in group.fields):
            if group.required:
                raise _missing(path, group.fields)
            return _LEFT_OUT
        absent = [f for f in group.fields if f.wire not in wire and f.required]
        if absent:
            raise _missing(path, absent)
        inner = {f.name: _decode_field(f, wire, path) for f in group.fields if f.wire in wire}
        unused = group.optional and all(v is None for v in inner.values())
        return None if unused else inner


_LEFT_OUT = object()  # a group whose fields were all left out (not used)


@dataclass(frozen=True)
class _Filter(_Object):
    """{column, op, values}: values is a list for in, not_in and between, else one value."""

    def decode(self, wire: Any, path: str) -> Any:
        out = super().decode(wire, path)
        values = out.pop("value")
        if out["op"] in LIST_OPS:
            out["value"] = values
        elif len(values) == 1:
            out["value"] = values[0]
        else:
            raise _wire_error(f"{path}.values", f"needs exactly one value for {out['op']}")
        return out


def _same(wire: Any, empty: Any) -> bool:
    """Wire value equal to the empty value (choices compared without case)."""
    if isinstance(wire, str) and isinstance(empty, str):
        return wire.casefold() == empty.casefold()
    if isinstance(empty, list):
        return isinstance(wire, list) and not wire and not empty
    # Exact type, so False and 0.0 never count as 0; nothing is serialised.
    return type(wire) is type(empty) and bool(wire == empty)


# ----- building nodes from a Pydantic JSON schema -----


def _range(schema: Mapping[str, Any]) -> list[str]:
    low, high = schema.get("minimum"), schema.get("maximum")
    if low is not None and high is not None:
        return [f"{low} to {high}"]
    return [f"min {low}"] if low is not None else [f"max {high}"] if high is not None else []


def _limits(schema: Mapping[str, Any]) -> list[str]:
    """The limits the grammar cannot carry, in a few words (checked after decoding)."""
    words = _range(schema)
    if schema.get("minLength", 0) > 1:
        words.append(f"min {schema['minLength']} characters")
    if "maxLength" in schema:
        words.append(f"max {schema['maxLength']} characters")
    if schema.get("minItems", 0) > 1:
        words.append(f"min {schema['minItems']} items")
    if "maxItems" in schema:
        words.append(f"max {schema['maxItems']} items")
    if "format" in schema:
        words.append("YYYY-MM-DD" if schema["format"] == "date" else f"format {schema['format']}")
    if not words:
        return []
    sentence = ", ".join(words)
    return [f"{sentence[0].upper()}{sentence[1:]}."]


def _join(*parts: str) -> str:
    return " ".join(p.strip() for p in parts if p and p.strip())


def _is_values_union(variants: list[Mapping[str, Any]]) -> bool:
    """A scalar, or a list of the same scalars (a filter value)."""
    scalars = {v.get("type") for v in variants if v.get("type") in _SCALAR_TYPES}
    arrays = [v for v in variants if v.get("type") == "array"]
    if len(arrays) != 1 or len(scalars) + 1 != len(variants):
        return False
    items = {v.get("type") for v in arrays[0].get("items", {}).get("anyOf", [])}
    return items == scalars


class _Builder:
    def __init__(self, defs: Mapping[str, Any], help_text: Mapping[str, str]) -> None:
        self.defs = defs
        self.help = help_text

    def resolve(self, schema: Mapping[str, Any]) -> Mapping[str, Any]:
        ref = schema.get("$ref")
        if isinstance(ref, str):
            return dict(self.defs[ref.rsplit("/", 1)[-1]])
        return schema

    def unwrap(self, schema: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
        """The schema without its null variant, and whether it had one (optional)."""
        schema = dict(self.resolve(schema))
        variants = schema.get("anyOf")
        if not (isinstance(variants, list) and {"type": "null"} in variants):
            return schema, False
        rest = [v for v in variants if v != {"type": "null"}]
        if len(rest) != 1:
            schema["anyOf"] = rest
            return schema, True
        inner = dict(self.resolve(rest[0]))
        # The outer keys (if any) win; the inner schema gives the type.
        outer = {k: v for k, v in schema.items() if k not in ("anyOf", "default")}
        return {**inner, **outer}, True

    def field(
        self, wire: str, name: str, schema: Mapping[str, Any], optional: bool, required: bool
    ) -> _Field:
        node = self.node(wire, schema)
        if optional:
            empty = json.dumps(node.empty())  # raises TypeError for an unsupported shape
            node = _with_description(node, _join(node.description, f"{empty} if unused."))
            if isinstance(node, _Choice):
                if NONE in node.values:
                    raise TypeError(f"{wire}: optional choice already has {NONE!r}")
                node = _Choice(node.description, (*node.values, NONE))
        return _Field(wire, name, node, optional, required)

    def member(self, name: str, schema: Mapping[str, Any], required: bool) -> _Member:
        resolved, optional = self.unwrap(schema)
        names = _GROUPS.get(name)
        if names is None:
            return self.field(name, name, resolved, optional, required)
        properties = resolved.get("properties", {})
        if set(properties) != set(names):
            raise TypeError(f"{name}: group fields {sorted(properties)} do not match _GROUPS")
        inner_required = set(resolved.get("required", []))
        fields = []
        for key, sub in properties.items():
            inner, inner_optional = self.unwrap(sub)
            if optional and not inner_optional:
                raise TypeError(f"{name}: an optional group needs every field optional")
            fields.append(self.field(names[key], key, inner, inner_optional, key in inner_required))
        return _Group(name, tuple(fields), optional, required)

    def node(self, name: str, schema: Mapping[str, Any]) -> _Node:
        schema = self.resolve(schema)
        help_text = _join(self.help.get(name, ""), *_limits(schema))
        if "anyOf" in schema:
            variants = [self.resolve(v) for v in schema["anyOf"]]
            if not _is_values_union(variants):
                raise TypeError(f"{name}: unsupported union")
            array = next(v for v in variants if v.get("type") == "array")
            return _Values(_join(self.help.get("values", ""), *_limits(array)))
        if "enum" in schema:
            return _Choice(help_text, tuple(str(v) for v in schema["enum"]))
        kind = schema.get("type")
        if kind == "object":
            return self.object(schema, help_text)
        if kind == "array":
            return _List(help_text, self.node(f"{name}[]", schema.get("items", {})))
        simple = _SIMPLE.get(str(kind))
        if simple is None:
            raise TypeError(f"{name}: unsupported schema {sorted(schema)}")
        return simple(help_text)

    def object(self, schema: Mapping[str, Any], help_text: str) -> _Object:
        description = _join(help_text, str(schema.get("description", "")))
        required = set(schema.get("required", []))
        members = tuple(
            self.member(key, sub, key in required)
            for key, sub in schema.get("properties", {}).items()
        )
        wires = [f.wire for f in _wire_fields(members)]
        if len(wires) != len(set(wires)):
            raise TypeError(f"duplicate wire field names in {wires}")
        values = [m for m in members if isinstance(m, _Field) and isinstance(m.node, _Values)]
        if not values:
            return _Object(description, members)
        if [m.name for m in values] != ["value"] or "op" not in wires:
            raise TypeError("filter values need a field named value next to op")
        renamed = tuple(
            _Field("values", m.name, m.node, m.optional, m.required) if m in values else m
            for m in members
        )
        return _Filter(description, renamed)


def _with_description(node: _Node, description: str) -> _Node:
    values = {**node.__dict__, "description": description}
    return type(node)(**values)


# ----- tools -----


@dataclass(frozen=True)
class WireTool:
    name: str
    description: str
    params: type[BaseModel]
    root: _Object

    def definition(self, *, strict: bool) -> BetaToolParam:
        """The tool definition sent to the API (every property required either way)."""
        definition: BetaToolParam = {
            "name": self.name,
            "description": self.description,
            "input_schema": self.root.schema(),
        }
        if strict:
            definition["strict"] = True
        return definition


def build_tool(
    name: str, description: str, params: type[BaseModel], help_text: Mapping[str, str]
) -> WireTool:
    schema = params.model_json_schema()
    builder = _Builder(schema.get("$defs", {}), help_text)
    root = builder.object({**schema, "description": ""}, "")
    return WireTool(name, description, params, root)


def _decode(tool: WireTool, wire: Mapping[str, Any]) -> dict[str, Any]:
    decoded = tool.root.decode(wire, "")
    assert isinstance(decoded, dict)  # noqa: S101 - _Object.decode returns a dict
    return decoded


def decode_arguments(
    tool: WireTool, wire: Mapping[str, Any], column_types: Mapping[str, str]
) -> dict[str, Any]:
    """The canonical arguments of a wire-form tool call (ParameterError if malformed).

    column_types maps each column name of the dataset to its inferred_type; it gives filter
    values their kind. "Not used" values become None. The result is not validated yet: use
    app/ai/tools.parse_tool_call, which decodes and validates every tool call.
    """
    decoded = _decode(tool, wire)
    filters = decoded.get("filters")
    if isinstance(filters, list):
        for i, item in enumerate(filters):
            kind = column_types.get(item["column"])
            path = f"filters.{i}.values"
            value = item["value"]
            if isinstance(value, list):
                item["value"] = [_typed(v, kind, f"{path}.{j}") for j, v in enumerate(value)]
            else:
                item["value"] = _typed(value, kind, f"{path}.0")
    return decoded


def _as_sent(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical arguments with filter values written as text, as the wire carries them."""
    out = dict(arguments)
    if isinstance(out.get("filters"), list):
        out["filters"] = [
            {**f, "value": [_as_text(v) for v in f["value"]]}
            if isinstance(f["value"], list)
            else {**f, "value": _as_text(f["value"])}
            for f in out["filters"]
        ]
    return out


def encode_arguments(tool: WireTool, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The wire form of valid canonical arguments; ToolEncodingError if it would not read
    back (for example an empty list where an empty list means "not used"). Filter values are
    compared as text: their kind is restored from the column type by decode_arguments."""
    canonical = tool.params.model_validate(dict(arguments)).model_dump(mode="json")
    wire = tool.root.encode(canonical)
    back = tool.params.model_validate(_decode(tool, wire)).model_dump(mode="json")
    expected = _as_sent(canonical)
    if back != expected:
        changed = sorted(k for k in expected if back.get(k) != expected[k])
        raise ToolEncodingError(
            f"{tool.name}: {', '.join(changed)} cannot be sent as given; its value would be "
            "read back as 'not used' (leave it out instead)."
        )
    assert isinstance(wire, dict)  # noqa: S101 - _Object.encode returns a dict
    return wire


def schema_counts(definitions: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """What the API's strict-mode limits count, over the strict tool definitions of a request."""
    counts = {"strict_tools": 0, "optional": 0, "unions": 0}

    def walk(schema: Any) -> None:
        if not isinstance(schema, Mapping):
            return
        if "anyOf" in schema or isinstance(schema.get("type"), list):
            counts["unions"] += 1
        properties = schema.get("properties", {})
        required = set(schema.get("required", []))
        counts["optional"] += sum(1 for key in properties if key not in required)
        for sub in properties.values():
            walk(sub)
        walk(schema.get("items"))
        for sub in schema.get("anyOf", []):
            walk(sub)

    for definition in definitions:
        if definition.get("strict"):
            counts["strict_tools"] += 1
            walk(definition["input_schema"])
    return counts


def _structure(schema: Any) -> Any:
    """A schema without its descriptions (what the grammar is compiled from)."""
    if not isinstance(schema, Mapping):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "properties":  # property names are kept, even one called "description"
            out[key] = {name: _structure(sub) for name, sub in value.items()}
        elif key == "items":
            out[key] = _structure(value)
        elif key != "description":
            out[key] = value
    return out


def grammar_size(definitions: Sequence[Mapping[str, Any]]) -> int:
    """Characters of the strict tools' input schemas as compact JSON without descriptions: a
    stable measure of what the API compiles into a grammar (its own limit is unpublished)."""
    strict = [_structure(d["input_schema"]) for d in definitions if d.get("strict")]
    return len(json.dumps(strict, sort_keys=True, separators=(",", ":")))


def unsupported_keywords(definitions: Sequence[Mapping[str, Any]]) -> set[str]:
    """Schema keywords outside ALLOWED_KEYWORDS (property names are not keywords)."""
    found: set[str] = set()

    def walk(schema: Any) -> None:
        if not isinstance(schema, Mapping):
            return
        found.update(k for k in schema if k not in ALLOWED_KEYWORDS)
        for sub in schema.get("properties", {}).values():
            walk(sub)
        walk(schema.get("items"))

    for definition in definitions:
        walk(definition["input_schema"])
    return found


_SIMPLE: dict[str, Callable[[str], _Node]] = {
    "string": _Text,
    "integer": _Whole,
    "boolean": _Flag,
}
