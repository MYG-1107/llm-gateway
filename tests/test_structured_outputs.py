"""Portable JSON-schema validation, token reservation, and API propagation tests."""

import pytest
from pydantic import ValidationError

from app.api.v1.chat import estimate_reserved_tokens, estimate_response_format_bytes
from app.billing.pricing import estimate_input_tokens
from app.schemas import ChatCompletionRequest, ChatMessage, JSONSchemaResponseFormat
from tests.structured_output_support import STRUCTURED_RESPONSE_FORMAT, STRUCTURED_SCHEMA


def _request(response_format: dict | None = STRUCTURED_RESPONSE_FORMAT) -> ChatCompletionRequest:
    return ChatCompletionRequest(
        messages=[ChatMessage(role="user", content="Extract a person record.")],
        max_tokens=64,
        response_format=response_format,
    )


def test_response_format_serializes_with_provider_schema_aliases() -> None:
    parsed = JSONSchemaResponseFormat.model_validate(STRUCTURED_RESPONSE_FORMAT)
    assert parsed.model_dump(by_alias=True, exclude_none=True) == STRUCTURED_RESPONSE_FORMAT


def test_portable_json_schema_response_format_is_accepted() -> None:
    response_format = JSONSchemaResponseFormat.model_validate(STRUCTURED_RESPONSE_FORMAT)
    assert response_format.type == "json_schema"
    assert response_format.json_schema.name == "person_record"
    assert response_format.json_schema.schema_definition == STRUCTURED_SCHEMA
    assert response_format.json_schema.strict is True


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "array", "items": {"type": "string"}},
        {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
        {
            "type": "object",
            "properties": {"name": {"type": "string"}, "age": {"type": "integer"}},
            "required": ["name"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {"name": {"$ref": "https://example.com/person.json"}},
            "required": ["name"],
            "additionalProperties": False,
        },
    ],
)
def test_strict_portable_schema_rejects_nonportable_shapes(schema: dict) -> None:
    request_format = {
        "type": "json_schema",
        "json_schema": {"name": "invalid_schema", "schema": schema, "strict": True},
    }
    with pytest.raises(ValidationError):
        JSONSchemaResponseFormat.model_validate(request_format)


def test_local_json_schema_references_are_supported() -> None:
    schema = {
        "type": "object",
        "$defs": {
            "person": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
                "additionalProperties": False,
            }
        },
        "properties": {"person": {"$ref": "#/$defs/person"}},
        "required": ["person"],
        "additionalProperties": False,
    }
    parsed = JSONSchemaResponseFormat.model_validate(
        {"type": "json_schema", "json_schema": {"schema": schema}}
    )
    assert parsed.json_schema.schema_definition == schema


def test_portable_schema_cannot_disable_strict_mode() -> None:
    with pytest.raises(ValidationError):
        JSONSchemaResponseFormat.model_validate(
            {
                "type": "json_schema",
                "json_schema": {
                    "schema": STRUCTURED_SCHEMA,
                    "strict": False,
                },
            }
        )


def test_schema_complexity_is_bounded() -> None:
    nested = {"type": "string"}
    for _ in range(34):
        nested = {"type": "array", "items": nested}
    schema = {
        "type": "object",
        "properties": {"nested": nested},
        "required": ["nested"],
        "additionalProperties": False,
    }
    with pytest.raises(ValidationError):
        JSONSchemaResponseFormat.model_validate(
            {"type": "json_schema", "json_schema": {"schema": schema}}
        )


def test_schema_bytes_are_included_in_token_and_budget_reservations() -> None:
    payload = _request()
    schema_bytes = estimate_response_format_bytes(payload)
    base_estimate = estimate_input_tokens(payload.messages)
    structured_estimate = estimate_input_tokens(
        payload.messages,
        additional_prompt_bytes=schema_bytes,
    )

    assert schema_bytes > 0
    assert structured_estimate == base_estimate + schema_bytes
    assert estimate_reserved_tokens(payload, default_max_tokens=128) == (
        structured_estimate + 64
    )


def test_text_only_request_does_not_add_schema_reservation_bytes() -> None:
    payload = _request(response_format=None)
    assert estimate_response_format_bytes(payload) == 0
    assert estimate_reserved_tokens(payload, default_max_tokens=128) == (
        estimate_input_tokens(payload.messages) + 64
    )
