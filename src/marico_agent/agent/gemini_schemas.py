"""Pydantic tool definitions -> google-genai `FunctionDeclaration`s.

`ToolDispatcher.tool_definitions()` gives provider-neutral JSON Schema (pydantic's
`model_json_schema()`). Gemini takes an OpenAPI-style subset, so this converter:

* drops keys Gemini does not take: `title`, `additionalProperties`, `$defs`, `default`
  (the Gemini Developer API refuses defaults), `examples`, `$schema`;
* resolves `$ref` against `$defs` (refusing cycles);
* turns `anyOf: [X, {"type": "null"}]` (pydantic's `X | None`) into X with `nullable=True`;
* turns `const` and `enum` into a STRING enum (`format="enum"`);
* keeps description, pattern, min/max length, minimum/maximum, items, required and the
  declared property order;
* omits `parameters` for a tool without arguments;
* raises `SchemaConversionError` on any key it does not understand, so an unsupported
  construct fails in the unit tests rather than as an HTTP 400 in the middle of a call.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from google.genai import types

DROPPED_KEYS = frozenset(
    {"title", "additionalProperties", "$defs", "definitions", "default", "examples", "$schema"}
)
_TYPES = {
    "string": types.Type.STRING,
    "integer": types.Type.INTEGER,
    "number": types.Type.NUMBER,
    "boolean": types.Type.BOOLEAN,
    "array": types.Type.ARRAY,
    "object": types.Type.OBJECT,
}
_STRING_FORMATS = frozenset({"enum", "date-time"})
_HANDLED_KEYS = frozenset(
    {
        "type", "description", "enum", "const", "format", "pattern", "minLength", "maxLength",
        "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "items", "minItems",
        "maxItems", "properties", "required", "anyOf", "oneOf", "$ref",
    }
)  # fmt: skip


class SchemaConversionError(ValueError):
    """A JSON Schema construct with no safe Gemini equivalent."""


def to_function_declarations(
    definitions: Iterable[Mapping[str, Any]],
) -> list[types.FunctionDeclaration]:
    return [to_function_declaration(d) for d in definitions]


def to_gemini_tool(definitions: Iterable[Mapping[str, Any]]) -> types.Tool | None:
    """One `types.Tool` holding every declaration, or None when no tool is available."""
    declarations = to_function_declarations(definitions)
    return types.Tool(function_declarations=declarations) if declarations else None


def to_function_declaration(definition: Mapping[str, Any]) -> types.FunctionDeclaration:
    name = definition["name"]
    parameters = definition.get("parameters") or {}
    try:
        schema = convert_schema(parameters, defs=parameters.get("$defs", {}))
    except SchemaConversionError as exc:
        raise SchemaConversionError(f"tool {name!r}: {exc}") from exc
    if schema.type is not types.Type.OBJECT:
        raise SchemaConversionError(f"tool {name!r}: parameters must be an object schema")
    return types.FunctionDeclaration(
        name=name,
        description=definition.get("description"),
        parameters=schema if schema.properties else None,
    )


def convert_schema(
    schema: Mapping[str, Any],
    *,
    defs: Mapping[str, Any] | None = None,
    _seen: tuple[str, ...] = (),
) -> types.Schema:
    """Convert one JSON Schema node (recursively) into a `types.Schema`."""
    defs = defs or {}
    unknown = set(schema) - _HANDLED_KEYS - DROPPED_KEYS
    if unknown:
        raise SchemaConversionError(f"unsupported JSON Schema keys {sorted(unknown)}")

    if "$ref" in schema:
        return _convert_ref(schema, defs, _seen)
    if "anyOf" in schema or "oneOf" in schema:
        return _convert_union(schema, defs, _seen)

    raw_type = schema.get("type")
    nullable = False
    if isinstance(raw_type, list):  # ["string", "null"]
        non_null = [t for t in raw_type if t != "null"]
        nullable = len(non_null) != len(raw_type)
        if len(non_null) != 1:
            raise SchemaConversionError(f"type list {raw_type} needs anyOf")
        raw_type = non_null[0]

    enum = _enum_values(schema)
    if raw_type is None and enum is not None:
        raw_type = "string"
    if raw_type not in _TYPES:
        raise SchemaConversionError(f"unsupported or missing type {raw_type!r}")

    fields: dict[str, Any] = {"type": _TYPES[raw_type]}
    if nullable:
        fields["nullable"] = True
    if "description" in schema:
        fields["description"] = schema["description"]
    if enum is not None:
        if raw_type != "string":
            raise SchemaConversionError("Gemini enums must be strings")
        fields["enum"] = enum
        fields["format"] = "enum"
    elif "format" in schema:
        if raw_type != "string" or schema["format"] not in _STRING_FORMATS:
            raise SchemaConversionError(f"unsupported format {schema['format']!r}")
        fields["format"] = schema["format"]

    _copy(schema, fields, {"pattern": "pattern", "minLength": "min_length",
                           "maxLength": "max_length", "minItems": "min_items",
                           "maxItems": "max_items"})  # fmt: skip
    _convert_bounds(schema, fields, raw_type)

    if raw_type == "array":
        if "items" not in schema:
            raise SchemaConversionError("array without items")
        fields["items"] = convert_schema(schema["items"], defs=defs, _seen=_seen)
    if raw_type == "object":
        properties = schema.get("properties", {})
        fields["properties"] = {
            key: convert_schema(value, defs=defs, _seen=_seen) for key, value in properties.items()
        }
        required = [key for key in schema.get("required", []) if key in properties]
        if required:
            fields["required"] = required
        if properties:
            fields["property_ordering"] = list(properties)
    return types.Schema(**fields)


def _convert_ref(
    schema: Mapping[str, Any], defs: Mapping[str, Any], seen: tuple[str, ...]
) -> types.Schema:
    ref = schema["$ref"]
    prefix = "#/$defs/"
    if not ref.startswith(prefix) or ref[len(prefix) :] not in defs:
        raise SchemaConversionError(f"unresolvable $ref {ref!r}")
    if ref in seen:
        raise SchemaConversionError(f"recursive $ref {ref!r} is not supported")
    target = dict(defs[ref[len(prefix) :]])
    if "description" in schema:  # a field's own description wins over the model docstring
        target["description"] = schema["description"]
    return convert_schema(target, defs=defs, _seen=(*seen, ref))


def _convert_union(
    schema: Mapping[str, Any], defs: Mapping[str, Any], seen: tuple[str, ...]
) -> types.Schema:
    options = list(schema.get("anyOf") or schema.get("oneOf") or [])
    non_null = [o for o in options if o.get("type") != "null"]
    nullable = len(non_null) != len(options)
    if not non_null:
        raise SchemaConversionError("a union of only null")

    if len(non_null) == 1:
        inner = dict(non_null[0])
        if "description" in schema:
            inner["description"] = schema["description"]
        converted = convert_schema(inner, defs=defs, _seen=seen)
        return converted.model_copy(update={"nullable": True}) if nullable else converted

    fields: dict[str, Any] = {
        "any_of": [convert_schema(o, defs=defs, _seen=seen) for o in non_null]
    }
    if nullable:
        fields["nullable"] = True
    if "description" in schema:
        fields["description"] = schema["description"]
    return types.Schema(**fields)


def _enum_values(schema: Mapping[str, Any]) -> list[str] | None:
    if "const" in schema:
        values = [schema["const"]]
    elif "enum" in schema:
        values = list(schema["enum"])
    else:
        return None
    values = [v for v in values if v is not None]
    if not all(isinstance(v, str) for v in values):
        raise SchemaConversionError(f"non-string enum values {values}")
    return values


def _copy(schema: Mapping[str, Any], fields: dict[str, Any], mapping: dict[str, str]) -> None:
    for source, target in mapping.items():
        if source in schema:
            fields[target] = schema[source]


def _convert_bounds(schema: Mapping[str, Any], fields: dict[str, Any], raw_type: str) -> None:
    for key, target in (("minimum", "minimum"), ("maximum", "maximum")):
        if key in schema:
            fields[target] = schema[key]
    exclusive = (("exclusiveMinimum", "minimum", 1), ("exclusiveMaximum", "maximum", -1))
    for key, target, step in exclusive:
        if key in schema:
            if raw_type != "integer":
                raise SchemaConversionError(f"{key} is only supported for integers")
            fields[target] = schema[key] + step
