"""Pydantic tool definitions -> google-genai FunctionDeclarations, for every tool and state."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Literal

import pytest
from google.genai import types
from pydantic import BaseModel, Field

from helpers import PRE_VERIFICATION_TOOLS, PRIVATE_TOOLS, ok, set_qty
from marico_agent.agent.gemini_schemas import (
    SchemaConversionError,
    convert_schema,
    to_function_declaration,
    to_function_declarations,
    to_gemini_tool,
)
from marico_agent.tools.registry import TOOLS, ToolDispatcher

FORBIDDEN = {"title", "additional_properties", "additionalProperties", "defs", "$defs", "ref",
             "$ref", "default"}  # fmt: skip
NO_ARG_TOOLS = {"get_retailer_brief", "get_cart", "get_order_summary"}
NULLABLE_FIELDS = {
    ("schedule_callback", "requested_after"),
    ("record_complaint", "related_sku_id"),
    ("record_market_insight", "competitor_brand"),
}


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def _definition(spec: Any) -> dict[str, Any]:
    return {"name": spec.name, "description": spec.description,
            "parameters": spec.input_model.model_json_schema()}  # fmt: skip


def _check_declaration(definition: dict[str, Any], declaration: types.FunctionDeclaration) -> None:
    """The converted declaration says exactly what the pydantic schema says, minus noise."""
    assert declaration.name == definition["name"]
    assert declaration.description == definition["description"]
    source = definition["parameters"]
    dumped = declaration.model_dump(mode="json", exclude_none=True)
    assert not _keys(dumped) & FORBIDDEN, dumped
    assert not _keys(declaration.model_dump(mode="json", exclude_none=True, by_alias=True)) & (
        FORBIDDEN
    )
    json.dumps(dumped)  # serialisable for the request body

    properties = source.get("properties", {})
    if not properties:
        assert declaration.parameters is None
        return
    params = declaration.parameters
    assert params is not None and params.type is types.Type.OBJECT
    assert list(params.properties) == list(properties) == params.property_ordering
    assert set(params.required or []) == set(source.get("required", []))
    for name, prop in properties.items():
        converted = params.properties[name]
        is_nullable = any(o.get("type") == "null" for o in prop.get("anyOf", []))
        assert bool(converted.nullable) is is_nullable, name
        if is_nullable:
            assert name not in (params.required or [])
        if "enum" in prop:
            assert converted.enum == prop["enum"] and converted.format == "enum"
            assert converted.type is types.Type.STRING
        for key, attr in (("maxLength", "max_length"), ("minLength", "min_length"),
                          ("pattern", "pattern"), ("minimum", "minimum"),
                          ("maximum", "maximum")):  # fmt: skip
            if key in prop:
                assert getattr(converted, attr) == prop[key], (name, key)


@pytest.mark.parametrize("spec", TOOLS, ids=[s.name for s in TOOLS])
def test_every_registered_tool_converts_faithfully(spec: Any) -> None:
    definition = _definition(spec)
    _check_declaration(definition, to_function_declaration(definition))


def test_tool_specific_details() -> None:
    declarations = {d.name: d for d in to_function_declarations(_definition(s) for s in TOOLS)}
    assert {n for n, d in declarations.items() if d.parameters is None} == NO_ARG_TOOLS
    for tool, field_name in NULLABLE_FIELDS:
        assert declarations[tool].parameters.properties[field_name].nullable is True

    qty = declarations["set_line_quantity"].parameters.properties["quantity_units"]
    assert (qty.type, qty.minimum, qty.maximum) == (types.Type.INTEGER, 0, 10_000)
    summary = declarations["place_order"].parameters.properties["summary_id"]
    assert summary.pattern == r"^SUM-[0-9A-F]{12}$"
    outcome = declarations["end_call"].parameters.properties["outcome"]
    assert "ORDER_PLACED" in outcome.enum and "WRONG_PARTY" in outcome.enum
    assert declarations["end_call"].parameters.required == ["outcome"]  # notes has a default
    # No tool lets the model supply a price, discount, MRP or distributor.
    all_fields = {f for d in declarations.values() if d.parameters
                  for f in d.parameters.properties}  # fmt: skip
    forbidden = ("price", "discount", "mrp", "distributor")
    assert not {f for f in all_fields if any(w in f for w in forbidden)}


# ----------------------------------------------------------------------------- per state


def _state_unverified(make_call: Callable) -> ToolDispatcher:
    return make_call(verified=False)[1]


def _state_verified(make_call: Callable) -> ToolDispatcher:
    return make_call()[1]


def _state_placed(make_call: Callable) -> ToolDispatcher:
    session, dispatcher = make_call()
    ok(set_qty(dispatcher, "P001", 2))
    summary = ok(dispatcher.dispatch("get_order_summary", {}))
    session.add_turn("retailer", "Haan, bhej do.")
    words = {"summary_id": summary["summary_id"], "confirmation_utterance": "Haan, bhej do."}
    ok(dispatcher.dispatch("place_order", words))
    return dispatcher


def _state_wrong_party(make_call: Callable) -> ToolDispatcher:
    session, dispatcher = make_call(verified=False)
    session.add_turn("retailer", "Galat number hai.")
    ok(dispatcher.dispatch("report_wrong_party", {"caller_statement": "Galat number hai."}))
    return dispatcher


def _state_ended(make_call: Callable) -> ToolDispatcher:
    _, dispatcher = make_call()
    ok(dispatcher.dispatch("end_call", {"outcome": "NO_ORDER"}))
    return dispatcher


STATES = {
    "UNVERIFIED": (_state_unverified, PRE_VERIFICATION_TOOLS),
    "VERIFIED": (_state_verified, (PRIVATE_TOOLS | PRE_VERIFICATION_TOOLS) - {"confirm_identity"}),
    "PLACED": (
        _state_placed,
        (PRIVATE_TOOLS | PRE_VERIFICATION_TOOLS)
        - {
            "confirm_identity",
            "set_line_quantity",
            "remove_line",
            "get_order_summary",
            "place_order",
        },
    ),  # fmt: skip
    "WRONG_PARTY": (_state_wrong_party, {"schedule_callback", "record_dnc", "end_call"}),
    "ENDED": (_state_ended, set()),
}


@pytest.mark.parametrize("state", list(STATES))
def test_declarations_follow_the_session_state(make_call: Callable, state: str) -> None:
    build, expected = STATES[state]
    dispatcher = build(make_call)
    definitions = dispatcher.tool_definitions()
    declarations = to_function_declarations(definitions)

    assert [d.name for d in declarations] == dispatcher.available_tool_names()
    assert {d.name for d in declarations} == set(expected)
    for definition, declaration in zip(definitions, declarations, strict=True):
        _check_declaration(definition, declaration)

    tool = to_gemini_tool(definitions)
    if expected:
        assert tool is not None and len(tool.function_declarations) == len(expected)
        json.dumps(tool.model_dump(mode="json", exclude_none=True))
    else:
        assert tool is None  # nothing to declare after end_call
    if state == "UNVERIFIED":
        assert not {d.name for d in declarations} & PRIVATE_TOOLS


# ----------------------------------------------------------------------------- converter


class _Line(BaseModel):
    """A nested line."""

    kind: Literal["A", "B"]
    tags: list[Literal["x", "y"]] = Field(default_factory=list, max_length=3)


class _Nested(BaseModel):
    line: _Line = Field(description="the line, described on the field")
    maybe_line: _Line | None = None
    choice: int | str
    fixed: Literal["ONLY"] = "ONLY"
    count: int = Field(gt=0, lt=10)


def test_refs_unions_arrays_const_and_exclusive_bounds() -> None:
    schema = _Nested.model_json_schema()
    assert "$defs" in schema  # the converter has real work to do
    params = to_function_declaration({"name": "t", "description": "d", "parameters": schema})
    props = params.parameters.properties
    assert not _keys(params.model_dump(mode="json", exclude_none=True)) & FORBIDDEN

    line = props["line"]
    assert line.type is types.Type.OBJECT and line.description == "the line, described on the field"
    assert line.properties["kind"].enum == ["A", "B"]
    tags = line.properties["tags"]
    assert tags.type is types.Type.ARRAY and tags.items.enum == ["x", "y"] and tags.max_items == 3
    assert props["maybe_line"].nullable is True and props["maybe_line"].type is types.Type.OBJECT
    assert [o.type for o in props["choice"].any_of] == [types.Type.INTEGER, types.Type.STRING]
    assert props["fixed"].enum == ["ONLY"]
    assert (props["count"].minimum, props["count"].maximum) == (1, 9)  # gt=0, lt=10


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        ({"type": "object", "properties": {"x": {"type": "string", "not": {}}}}, "unsupported"),
        ({"type": "object", "properties": {"x": {"enum": [1, 2]}}}, "non-string enum"),
        ({"type": "object", "properties": {"x": {"type": "number", "exclusiveMinimum": 0}}},
         "only supported for integers"),
        ({"type": "object", "properties": {"x": {"$ref": "#/$defs/Missing"}}}, "unresolvable"),
        ({"type": "object", "properties": {"x": {"$ref": "#/$defs/A"}},
          "$defs": {"A": {"type": "object", "properties": {"a": {"$ref": "#/$defs/A"}}}}},
         "recursive"),
        ({"type": "object", "properties": {"x": {"type": "array"}}}, "array without items"),
        ({"type": "object", "properties": {"x": {"type": "string", "format": "uuid"}}},
         "unsupported format"),
        ({"type": "string"}, "must be an object"),
    ],
)  # fmt: skip
def test_unsupported_schemas_fail_loudly(schema: dict[str, Any], message: str) -> None:
    with pytest.raises(SchemaConversionError, match=message):
        to_function_declaration({"name": "bad_tool", "description": "x", "parameters": schema})


def test_nullable_type_list_and_bare_nullable() -> None:
    converted = convert_schema({"type": ["string", "null"], "maxLength": 5})
    assert converted.nullable is True and converted.type is types.Type.STRING
    assert converted.max_length == 5
    with pytest.raises(SchemaConversionError):
        convert_schema({"anyOf": [{"type": "null"}]})
