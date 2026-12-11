"""Strict tool schemas generated from the Pydantic parameter models, and their decoder.

The API's strict mode (structured outputs) allows at most 24 optional parameters and 16 union
parameters across all strict tools of a request, and none of minLength, maxLength, minimum,
maximum or maxItems. The parameter models have far more (every optional date range, filter
value and dimension), so the schema the model sees is a "wire" form of the same parameters
(the owner chose this, option A of the step 5.1a plan):

- Every property is required. An optional parameter that is not used has a fixed empty value:
  "" for text, 0 for a whole number, [] for a list, "none" for a choice, and, for an optional
  object, every one of its fields empty.
- A value that may be text, a number or true/false (a filter value) is sent as
  {"kind": ..., "text": ...}, so 2, 2.0, "2" and true stay distinct; a value that may also be
  a list is sent as {"is_list": ..., "items": [...]}.
- Unsupported limits (lengths, ranges, list sizes) move into the descriptions; the Pydantic
  models still enforce them after decoding (app/analytics/registry.validate_arguments).

decode_arguments turns the wire form back into the canonical arguments the registry validates.
encode_arguments is its inverse, used by tests and evaluation: it refuses any value the wire
form cannot carry exactly (an empty value that would be read back as "not used"), checked by
decoding what it encoded.

Nothing here depends on a dataset: column names are free text, so the schemas, and with them
the prompt cache and the API's compiled grammar, are the same for every request.
"""

from __future__ import annotations

import json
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
SCALAR_KINDS = ("string", "integer", "number", "boolean")
_JSON_KIND = {"string": "string", "integer": "integer", "number": "number", "boolean": "boolean"}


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
        # Strict outputs do not guarantee the case of enum values (structured-outputs docs).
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


def _scalar_text(value: Any) -> tuple[str, str]:
    if isinstance(value, bool):
        return "boolean", "true" if value else "false"
    if isinstance(value, int):
        return "integer", str(value)
    if isinstance(value, float):
        return "number", repr(value)
    return "string", str(value)


def _scalar_value(kind: Any, text: Any, path: str) -> Any:
    if not isinstance(text, str):
        raise _wire_error(path, "text must be text")
    try:
        if kind == "string":
            return text
        if kind == "integer":
            return int(text.strip())
        if kind == "number":
            return float(text.strip())
    except ValueError as exc:
        raise _wire_error(path, f"is not a valid {kind}") from exc
    if kind == "boolean" and text.strip().casefold() in ("true", "false"):
        return text.strip().casefold() == "true"
    raise _wire_error(path, "has an unknown kind or value")


@dataclass(frozen=True)
class _Scalar(_Node):
    """Text, a whole number, a number or true/false, carried as {kind, text}."""

    kinds: tuple[str, ...]

    def schema(self) -> dict[str, Any]:
        return self._described(
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(self.kinds)},
                    "text": {
                        "type": "string",
                        "description": "The value written as text: 12.5, 2026-03-31, true.",
                    },
                },
                "required": ["kind", "text"],
                "additionalProperties": False,
            }
        )

    def empty(self) -> Any:
        raise TypeError("an optional scalar union has no empty value")

    def encode(self, value: Any) -> Any:
        kind, text = _scalar_text(value)
        return {"kind": kind, "text": text}

    def decode(self, wire: Any, path: str) -> Any:
        if not isinstance(wire, Mapping) or set(wire) != {"kind", "text"}:
            raise _wire_error(path, "must have kind and text")
        kind = str(wire["kind"]).casefold()
        if kind not in self.kinds:
            raise _wire_error(path, "has an unknown kind")
        return _scalar_value(kind, wire["text"], path)


@dataclass(frozen=True)
class _ScalarOrList(_Node):
    """One scalar or a list of them, carried as {is_list, items}."""

    scalar: _Scalar

    def schema(self) -> dict[str, Any]:
        return self._described(
            {
                "type": "object",
                "properties": {
                    "is_list": {
                        "type": "boolean",
                        "description": "true for in, not_in and between; otherwise false with "
                        "exactly one item.",
                    },
                    "items": {"type": "array", "items": self.scalar.schema()},
                },
                "required": ["is_list", "items"],
                "additionalProperties": False,
            }
        )

    def empty(self) -> Any:
        raise TypeError("an optional scalar-or-list has no empty value")

    def encode(self, value: Any) -> Any:
        if isinstance(value, list):
            return {"is_list": True, "items": [self.scalar.encode(v) for v in value]}
        return {"is_list": False, "items": [self.scalar.encode(value)]}

    def decode(self, wire: Any, path: str) -> Any:
        if not isinstance(wire, Mapping) or set(wire) != {"is_list", "items"}:
            raise _wire_error(path, "must have is_list and items")
        items = wire["items"]
        if not isinstance(items, list) or not isinstance(wire["is_list"], bool):
            raise _wire_error(path, "must have is_list and items")
        values = [self.scalar.decode(v, f"{path}.items.{i}") for i, v in enumerate(items)]
        if wire["is_list"]:
            return values
        if len(values) != 1:
            raise _wire_error(path, "needs exactly one item when is_list is false")
        return values[0]


@dataclass(frozen=True)
class _Field:
    node: _Node
    optional: bool


@dataclass(frozen=True)
class _Object(_Node):
    fields: tuple[tuple[str, _Field], ...]

    def schema(self) -> dict[str, Any]:
        properties = {name: f.node.schema() for name, f in self.fields}
        return self._described(
            {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            }
        )

    def empty(self) -> Any:
        if not all(f.optional for _, f in self.fields):
            raise TypeError("an optional object needs every field optional")
        return {name: f.node.empty() for name, f in self.fields}

    def encode(self, value: Any) -> Any:
        out: dict[str, Any] = {}
        for name, f in self.fields:
            item = value.get(name)
            out[name] = f.node.empty() if f.optional and item is None else f.node.encode(item)
        return out

    def is_empty(self, wire: Any) -> bool:
        if not isinstance(wire, Mapping) or set(wire) != {name for name, _ in self.fields}:
            return False
        return all(f.optional and f.node.is_empty(wire[name]) for name, f in self.fields)

    def decode(self, wire: Any, path: str) -> Any:
        if not isinstance(wire, Mapping):
            raise _wire_error(path, "must be an object")
        missing = [name for name, _ in self.fields if name not in wire]
        extra = [name for name in wire if name not in dict(self.fields)]
        if missing or extra:
            raise _wire_error(path, "has missing or unknown fields")
        out: dict[str, Any] = {}
        for name, f in self.fields:
            sub = f"{path}.{name}" if path else name
            item = wire[name]
            if f.optional and f.node.is_empty(item):
                out[name] = None
            else:
                out[name] = f.node.decode(item, sub)
        return out


def _same(wire: Any, empty: Any) -> bool:
    """Wire value equal to the empty value (choices compared without case)."""
    if isinstance(wire, str) and isinstance(empty, str):
        return wire.casefold() == empty.casefold()
    return json.dumps(wire, sort_keys=True) == json.dumps(empty, sort_keys=True)


# ----- building nodes from a Pydantic JSON schema -----

_LIMIT_WORDS: tuple[tuple[str, Callable[[Any], str]], ...] = (
    ("minLength", lambda v: f"at least {v} characters"),
    ("maxLength", lambda v: f"at most {v} characters"),
    ("minimum", lambda v: f"at least {v}"),
    ("maximum", lambda v: f"at most {v}"),
    ("minItems", lambda v: f"at least {v} items"),
    ("maxItems", lambda v: f"at most {v} items"),
    ("format", lambda v: "a date as YYYY-MM-DD" if v == "date" else f"format {v}"),
)


def _limits(schema: Mapping[str, Any]) -> list[str]:
    """The limits the grammar cannot carry, as one sentence (checked after decoding)."""
    words = [
        describe(schema[key])
        for key, describe in _LIMIT_WORDS
        if key in schema and not (key in ("minLength", "minItems") and schema[key] <= 1)
    ]
    return [f"Limits: {'; '.join(words)}."] if words else []


def _join(*parts: str) -> str:
    return " ".join(p.strip() for p in parts if p and p.strip())


class _Builder:
    def __init__(self, defs: Mapping[str, Any], help_text: Mapping[str, str]) -> None:
        self.defs = defs
        self.help = help_text

    def resolve(self, schema: Mapping[str, Any]) -> Mapping[str, Any]:
        ref = schema.get("$ref")
        if isinstance(ref, str):
            return dict(self.defs[ref.rsplit("/", 1)[-1]])
        return schema

    def field(self, name: str, schema: Mapping[str, Any]) -> _Field:
        schema = dict(self.resolve(schema))
        variants = schema.get("anyOf")
        optional = False
        if isinstance(variants, list) and {"type": "null"} in variants:
            optional = True
            rest = [v for v in variants if v != {"type": "null"}]
            if len(rest) == 1:
                del schema["anyOf"]
                inner = dict(self.resolve(rest[0]))
                # The outer description (if any) wins; the inner schema gives the type.
                schema = {**inner, **{k: v for k, v in schema.items() if k != "default"}}
            else:
                schema["anyOf"] = rest
        node = self.node(name, schema)
        if optional:
            empty = json.dumps(node.empty())  # raises TypeError for an unsupported shape
            node = _with_description(node, _join(node.description, f"Use {empty} when not needed."))
            if isinstance(node, _Choice):
                if NONE in node.values:
                    raise TypeError(f"{name}: optional choice already has {NONE!r}")
                node = _Choice(node.description, (*node.values, NONE))
        return _Field(node, optional)

    def node(self, name: str, schema: Mapping[str, Any]) -> _Node:
        schema = self.resolve(schema)
        help_text = _join(self.help.get(name, ""), *_limits(schema))
        if "anyOf" in schema:
            return self.union(name, schema["anyOf"], help_text)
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
        fields = tuple(
            (key, self.field(key, sub)) for key, sub in schema.get("properties", {}).items()
        )
        return _Object(description, fields)

    def union(self, name: str, variants: list[Any], help_text: str) -> _Node:
        resolved = [self.resolve(v) for v in variants]
        scalars = tuple(v.get("type") for v in resolved if v.get("type") in SCALAR_KINDS)
        arrays = [v for v in resolved if v.get("type") == "array"]
        if len(scalars) + len(arrays) != len(resolved) or len(arrays) > 1:
            raise TypeError(f"{name}: unsupported union")
        scalar = _Scalar("", tuple(_JSON_KIND[str(k)] for k in scalars))
        if not arrays:
            return _Scalar(help_text, scalar.kinds)
        item_kinds = self.union(f"{name}[]", arrays[0].get("items", {}).get("anyOf", []), "")
        if not isinstance(item_kinds, _Scalar) or item_kinds.kinds != scalar.kinds:
            raise TypeError(f"{name}: list items must match the single value")
        return _ScalarOrList(_join(help_text, *_limits(arrays[0])), scalar)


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

    def definition(self) -> BetaToolParam:
        """The tool definition sent to the API (strict, every property required)."""
        return {
            "name": self.name,
            "description": self.description,
            "strict": True,
            "input_schema": self.root.schema(),
        }


def build_tool(
    name: str, description: str, params: type[BaseModel], help_text: Mapping[str, str]
) -> WireTool:
    schema = params.model_json_schema()
    builder = _Builder(schema.get("$defs", {}), help_text)
    root = builder.object({**schema, "description": ""}, "")
    return WireTool(name, description, params, root)


def decode_arguments(tool: WireTool, wire: Mapping[str, Any]) -> dict[str, Any]:
    """The canonical arguments of a wire-form tool call (ParameterError if malformed).

    "Not used" values become None; the result is then validated by the parameter model.
    """
    decoded = tool.root.decode(wire, "")
    assert isinstance(decoded, dict)  # noqa: S101 - _Object.decode returns a dict
    return decoded


def encode_arguments(tool: WireTool, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The wire form of valid canonical arguments; ToolEncodingError if it would not read
    back exactly (for example an empty list where an empty list means "not used")."""
    canonical = tool.params.model_validate(dict(arguments)).model_dump(mode="json")
    wire = tool.root.encode(canonical)
    back = tool.params.model_validate(decode_arguments(tool, wire)).model_dump(mode="json")
    if back != canonical:
        changed = sorted(k for k in canonical if back.get(k) != canonical[k])
        raise ToolEncodingError(
            f"{tool.name}: {', '.join(changed)} cannot be sent as given; its value would be "
            "read back as 'not used' (leave it out instead)."
        )
    assert isinstance(wire, dict)  # noqa: S101 - _Object.encode returns a dict
    return wire


def schema_counts(definitions: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """What the API's strict-mode limits count, over all tool definitions of a request."""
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
        counts["strict_tools"] += bool(definition.get("strict"))
        walk(definition["input_schema"])
    return counts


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
