"""Contract checks against `contracts/openapi/catalog.yaml` (CLAUDE.md rule 4, ADR-16 G5).

1. The operations (path, method, operationId) of `app.openapi()` equal the contract's.
2. The contract's examples are what the seeded database returns: the price-quote and snapshot
   `200` examples and the `400 tenant-required` example. Generated timestamps (`quoted_at`,
   `generated_at`, `correlation_id`) are not compared; the snapshot's promotion `valid_until` is
   seed data that deliberately lies in the future (migration 0002), so it is checked for being
   a UTC time, not for the example's value. The snapshot example lists two of the three seeded
   items; each listed item must equal the seeded one.
3. The Alembic migrations create exactly the tables of the SQLAlchemy models.

No YAML parser is a declared dependency of this workspace (see
`libs/platform/tests/test_ci_workflows.py`), so `_YamlSubset` reads the subset of YAML the
contracts use (block mappings and sequences, `|` block scalars, flow collections, quoted and
plain scalars) and fails loudly on anything else.
"""

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from catalog_service.infrastructure.models import Base

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACT = REPO_ROOT / "contracts" / "openapi" / "catalog.yaml"
HTTP_METHODS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}
QUOTE = "/internal/catalog/price-quote"
SNAPSHOT = "/internal/catalog/snapshot"


# Minimal YAML reader ----------------------------------------------------------------------

_KEY = re.compile(
    r"""^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'\[{#\-][^#]*?|-[^\s][^#]*?):(?:\s+|$)"""
)
_INT = re.compile(r"^[-+]?\d+$")


class _YamlSubset:
    def __init__(self, text: str) -> None:
        self.lines = text.splitlines()
        self.i = 0

    @staticmethod
    def _indent(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def _skip(self) -> None:
        while self.i < len(self.lines):
            stripped = self.lines[self.i].strip()
            if stripped and not stripped.startswith("#"):
                return
            self.i += 1

    def parse(self) -> Any:
        self._skip()
        value = self._block(self._indent(self.lines[self.i]))
        self._skip()
        if self.i != len(self.lines):
            raise ValueError(f"unexpected content at line {self.i + 1}")
        return value

    def _block(self, indent: int) -> Any:
        content = self.lines[self.i].strip()
        if content == "-" or content.startswith("- "):
            return self._sequence(indent)
        return self._mapping(indent)

    def _mapping(self, indent: int) -> dict[str, Any]:
        result: dict[str, Any] = {}
        while True:
            self._skip()
            if self.i >= len(self.lines) or self._indent(self.lines[self.i]) < indent:
                return result
            line = self.lines[self.i]
            if self._indent(line) > indent:
                raise ValueError(f"bad indentation at line {self.i + 1}")
            content = line.strip()
            if content.startswith("- "):
                return result
            match = _KEY.match(content)
            if not match:
                raise ValueError(f"expected a mapping key at line {self.i + 1}: {content!r}")
            key = self._scalar(match.group(1).strip())
            self.i += 1
            result[str(key)] = self._value(content[match.end() :], indent)

    def _sequence(self, indent: int) -> list[Any]:
        result: list[Any] = []
        while True:
            self._skip()
            if self.i >= len(self.lines):
                return result
            line = self.lines[self.i]
            content = line.strip()
            if self._indent(line) != indent or not (content == "-" or content.startswith("- ")):
                return result
            after = content[1:].lstrip()
            if after and not after.startswith(("{", "[", '"', "'")) and _KEY.match(after):
                # "- key: value" opens a mapping indented at the position of "key".
                self.lines[self.i] = " " * (indent + len(content) - len(after)) + after
                result.append(self._mapping(indent + len(content) - len(after)))
            else:
                self.i += 1
                result.append(self._value(after, indent))

    def _value(self, rest: str, indent: int) -> Any:
        rest = self._strip_comment(rest).strip()
        if rest in ("|", "|-"):
            return self._block_scalar(indent, keep_newline=rest == "|")
        if rest:
            return self._scalar(rest)
        self._skip()
        if self.i >= len(self.lines):
            return None
        next_line = self.lines[self.i]
        next_indent = self._indent(next_line)
        if next_indent > indent or (next_indent == indent and next_line.strip().startswith("- ")):
            return self._block(next_indent)
        return None

    def _block_scalar(self, indent: int, keep_newline: bool) -> str:
        collected: list[str] = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip() and self._indent(line) <= indent:
                break
            collected.append(line)
            self.i += 1
        while collected and not collected[-1].strip():
            collected.pop()
        if not collected:
            return ""
        base = min(self._indent(line) for line in collected if line.strip())
        text = "\n".join(line[base:] for line in collected)
        return text + "\n" if keep_newline else text

    @staticmethod
    def _strip_comment(text: str) -> str:
        quote = None
        for index, char in enumerate(text):
            if quote:
                if char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif char == "#" and (index == 0 or text[index - 1] == " "):
                return text[:index]
        return text

    def _scalar(self, text: str) -> Any:
        text = text.strip()
        if text.startswith('"'):
            return json.loads(text)
        if text.startswith("'"):
            return text[1:-1].replace("''", "'")
        if text.startswith("["):
            return [self._scalar(part) for part in self._split_flow(text[1:-1])]
        if text.startswith("{"):
            result = {}
            for part in self._split_flow(text[1:-1]):
                match = _KEY.match(part.strip())
                if not match:
                    raise ValueError(f"bad flow mapping entry: {part!r}")
                result[str(self._scalar(match.group(1)))] = self._scalar(
                    part.strip()[match.end() :]
                )
            return result
        if text in ("null", "~"):
            return None
        if text in ("true", "false"):
            return text == "true"
        if _INT.match(text):
            return int(text)
        if text.startswith(("&", "*", "!", "|", ">")):
            raise ValueError(f"unsupported YAML construct: {text!r}")
        return text

    @staticmethod
    def _split_flow(text: str) -> list[str]:
        parts, depth, quote, current = [], 0, None, ""
        for char in text:
            if quote:
                quote = None if char == quote else quote
            elif char in "\"'":
                quote = char
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
            elif char == "," and depth == 0:
                parts.append(current)
                current = ""
                continue
            current += char
        if current.strip():
            parts.append(current)
        return [part.strip() for part in parts]


def load_contract() -> dict[str, Any]:
    return _YamlSubset(CONTRACT.read_text(encoding="utf-8")).parse()


def test_yaml_subset_reader() -> None:
    sample = """
a:
  b: |
    line one
    line two
  c: [x, "y z", 3]
  d: { k: v w, n: null }
  "200":
    - p: 1
      q: true
    - { r: s }
  e:
  - 'it''s'
"""
    assert _YamlSubset(sample).parse() == {
        "a": {
            "b": "line one\nline two\n",
            "c": ["x", "y z", 3],
            "d": {"k": "v w", "n": None},
            "200": [{"p": 1, "q": True}, {"r": "s"}],
            "e": ["it's"],
        }
    }


# 1. Operations ----------------------------------------------------------------------------


def _operations(paths: dict[str, Any]) -> set[tuple[str, str, str]]:
    return {
        (path, method, operation["operationId"])
        for path, operations in paths.items()
        for method, operation in operations.items()
        if method in HTTP_METHODS
    }


def test_operations_equal_contract(client: TestClient) -> None:
    contract = load_contract()
    assert contract["openapi"].startswith("3.1")
    assert _operations(client.app.openapi()["paths"]) == _operations(contract["paths"])


def test_documented_parameters_match_contract(client: TestClient) -> None:
    contract = load_contract()
    params = contract["components"]["parameters"]
    actual = client.app.openapi()["paths"]
    for path, method in ((QUOTE, "post"), (SNAPSHOT, "get")):
        expected = set()
        for ref in contract["paths"][path][method]["parameters"]:
            spec = params[ref["$ref"].rsplit("/", 1)[1]] if "$ref" in ref else ref
            expected.add((spec["name"].lower(), spec["in"], spec["required"]))
        got = {
            (p["name"].lower(), p["in"], p.get("required", False))
            for p in actual[path][method]["parameters"]
        }
        assert got == expected, path


# 2. Examples ------------------------------------------------------------------------------


def _example(operation: dict[str, Any], status: str) -> Any:
    return operation["responses"][status]["content"]["application/json"]["example"]


def _is_utc_time(value: str) -> bool:
    return value.endswith("Z") and datetime.fromisoformat(value).utcoffset().total_seconds() == 0


def test_price_quote_example_matches_seed(client: TestClient) -> None:
    operation = load_contract()["paths"][QUOTE]["post"]
    request = operation["requestBody"]["content"]["application/json"]["example"]
    expected = _example(operation, "200")

    response = client.post(QUOTE, json=request, headers={"X-Tenant-Id": "rest_42"})
    assert response.status_code == 200
    body = response.json()
    assert _is_utc_time(body.pop("quoted_at"))
    expected = {k: v for k, v in expected.items() if k != "quoted_at"}
    assert body == expected


def test_snapshot_example_matches_seed(client: TestClient) -> None:
    expected = _example(load_contract()["paths"][SNAPSHOT]["get"], "200")
    response = client.get(SNAPSHOT, headers={"X-Tenant-Id": "rest_42"})
    assert response.status_code == 200
    body = response.json()
    assert _is_utc_time(body["generated_at"])
    assert body["next_cursor"] == expected["next_cursor"]

    by_id = {item["product_id"]: item for item in body["items"]}
    for example_item in expected["items"]:
        actual = dict(by_id[example_item["product_id"]])
        example_item = dict(example_item)
        if example_item["active_promotion"] is not None:
            example_promotion = dict(example_item["active_promotion"])
            actual_promotion = dict(actual["active_promotion"])
            assert _is_utc_time(actual_promotion.pop("valid_until"))
            example_promotion.pop("valid_until")
            assert actual_promotion == example_promotion
            example_item.pop("active_promotion")
            actual.pop("active_promotion")
        assert actual == example_item


def test_tenant_required_example_matches(client: TestClient) -> None:
    contract = load_contract()
    expected = contract["components"]["responses"]["TenantRequired"]["content"][
        "application/problem+json"
    ]["example"]
    response = client.post(QUOTE, json={"items": [{"product_id": "p_12", "qty": 1}]})
    assert response.status_code == 400
    body = response.json()
    assert body.pop("correlation_id") == response.headers["X-Correlation-Id"]
    assert body == {k: v for k, v in expected.items() if k != "correlation_id"}


# 3. Migrations match the models -----------------------------------------------------------


def test_migrations_match_models(engine: AsyncEngine) -> None:
    async def diff() -> list:
        async with engine.connect() as connection:
            return await connection.run_sync(
                lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
            )

    assert asyncio.run(diff()) == []
