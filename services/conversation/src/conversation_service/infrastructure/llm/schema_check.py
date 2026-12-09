"""Minimal runtime check of a structured answer against a JSON schema (SAD 9.5).

Covers `type`, `properties`, `required`, `items`, `enum` and `additionalProperties: false`,
which is what the strict `response_format` schemas of this service use. Anything richer is
still enforced by the provider (`strict: true`); this is the second line of defence.
"""

from collections.abc import Mapping
from typing import Any

_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
}


def schema_violation(value: Any, schema: Mapping[str, Any], path: str = "$") -> str | None:
    """Return a description of the first violation, or None when `value` conforms."""
    expected = schema.get("type")
    if expected is not None:
        names = [expected] if isinstance(expected, str) else list(expected)
        ok = False
        for name in names:
            if isinstance(value, bool) and name in ("integer", "number"):
                continue
            if isinstance(value, _TYPES.get(name, ())):
                ok = True
        if not ok:
            return f"{path}: expected {expected}, got {type(value).__name__}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: value not in enum"
    if isinstance(value, dict):
        properties: Mapping[str, Any] = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                return f"{path}: missing required key {key!r}"
        for key, item in value.items():
            if key in properties:
                problem = schema_violation(item, properties[key], f"{path}.{key}")
                if problem:
                    return problem
            elif schema.get("additionalProperties") is False:
                return f"{path}: unexpected key {key!r}"
    if isinstance(value, list) and isinstance(schema.get("items"), Mapping):
        for index, item in enumerate(value):
            problem = schema_violation(item, schema["items"], f"{path}[{index}]")
            if problem:
                return problem
    return None
