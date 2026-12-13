"""Shared valid strict JSON schema used by provider adapter and API tests."""

STRUCTURED_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "age": {"type": "integer"},
    },
    "required": ["name", "age"],
    "additionalProperties": False,
}

STRUCTURED_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "person_record",
        "description": "A normalized person record.",
        "schema": STRUCTURED_SCHEMA,
        "strict": True,
    },
}
