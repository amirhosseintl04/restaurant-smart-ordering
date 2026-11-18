"""Acceptance test for backlog task I1-13: Kong routes and role tags follow SAD 11.2.

Every public path of SAD 11.2 must be served by exactly one route of ``gateway/kong.yml.tmpl``
whose tags admit exactly the callers of the SAD "Caller" column, and no path of SAD 11.3
(``/internal/*``, ``/health/*``) may match any route. The template is read with a small
reader for its block-style subset, because no YAML library is a workspace dependency.
"""

import re
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parents[3] / "gateway" / "kong.yml.tmpl"

ADAPTER = "caller:adapter"
STAFF = "role:staff"
MANAGER = "role:manager"
TECH_ADMIN = "role:platform_tech_admin"
FINANCE_ADMIN = "role:platform_finance_admin"
NONE = "auth:none"

# SAD 11.2, one row per method and path, with a sample concrete path and the Caller column.
SAD_11_2 = [
    ("POST", "/v1/chat/messages", {ADAPTER}),
    ("GET", "/v1/orders", {STAFF}),
    ("GET", "/v1/orders/ord_1", {STAFF, ADAPTER}),
    ("PATCH", "/v1/orders/ord_1/status", {STAFF}),
    ("POST", "/v1/orders/ord_1/cancel", {STAFF}),
    ("GET", "/v1/menu-items", {MANAGER}),
    ("POST", "/v1/menu-items", {MANAGER}),
    ("PATCH", "/v1/menu-items/item_1", {MANAGER}),
    ("PATCH", "/v1/menu-items/item_1/availability", {STAFF}),
    ("PUT", "/v1/menu-items/item_1/complements", {MANAGER}),
    ("GET", "/v1/promotions", {MANAGER}),
    ("POST", "/v1/promotions", {MANAGER}),
    ("GET", "/v1/reports/suggestions", {MANAGER}),
    ("GET", "/v1/reports/sales", {MANAGER}),
    ("POST", "/v1/auth/login", {NONE}),
    ("POST", "/v1/auth/refresh", {NONE}),
    ("POST", "/v1/staff", {MANAGER}),
    ("POST", "/v1/admin/restaurants", {TECH_ADMIN}),
    ("POST", "/v1/admin/restaurants/rest_1/suspend", {TECH_ADMIN}),
    ("GET", "/v1/admin/plans", {FINANCE_ADMIN}),
    ("POST", "/v1/admin/plans", {FINANCE_ADMIN}),
    ("GET", "/v1/admin/invoices", {FINANCE_ADMIN}),
]

# SAD 11.3: reachable on the internal network only.
SAD_11_3 = [
    ("POST", "/internal/orders"),
    ("PATCH", "/internal/orders/ord_1/items"),
    ("GET", "/internal/orders/ord_1"),
    ("POST", "/internal/catalog/price-quote"),
    ("GET", "/internal/catalog/snapshot"),
    ("GET", "/internal/customers/by-channel"),
    ("GET", "/health/live"),
    ("GET", "/health/ready"),
]


def _strings(inline: str) -> list[str]:
    return [item.strip().strip('"') for item in inline.split(",") if item.strip()]


def _service_routes() -> list[dict]:
    """Routes under ``services:`` (indented six spaces); the top-level catch-all is excluded."""
    text = TEMPLATE.read_text(encoding="utf-8")
    section = text.split("\nservices:\n", 1)[1].split("\nroutes:\n", 1)[0]
    routes: list[dict] = []
    in_paths = False
    for line in section.splitlines():
        if match := re.fullmatch(r" {6}- name: (\S+)", line):
            routes.append({"name": match[1], "methods": [], "paths": [], "tags": set()})
            in_paths = False
            continue
        if not routes:
            continue
        route = routes[-1]
        if in_paths and (match := re.fullmatch(r' {10}- "(.+)"', line)):
            route["paths"].append(match[1])
            continue
        in_paths = False
        if match := re.fullmatch(r" {8}methods: \[(.*)\]", line):
            route["methods"] = _strings(match[1])
        elif match := re.fullmatch(r" {8}paths: \[(.*)\]", line):
            route["paths"] = _strings(match[1])
        elif re.fullmatch(r" {8}paths:", line):
            in_paths = True
        elif match := re.fullmatch(r" {8}tags: \[(.*)\]", line):
            route["tags"] = set(_strings(match[1]))
    for route in routes:
        assert route["methods"] and route["paths"] and route["tags"], f"unreadable: {route}"
    return routes


def _matching(method: str, path: str) -> list[dict]:
    """Kong regex paths start with ``~`` and are anchored at the start of the path."""
    found = []
    for route in _service_routes():
        if method not in route["methods"]:
            continue
        for pattern in route["paths"]:
            assert pattern.startswith("~/") and pattern.endswith("$"), f"unanchored: {pattern}"
            if re.match(pattern[1:], path):
                found.append(route)
                break
    return found


@pytest.mark.parametrize(("method", "path", "callers"), SAD_11_2)
def test_each_public_path_has_one_route_admitting_the_sad_callers(
    method: str, path: str, callers: set[str]
) -> None:
    routes = _matching(method, path)
    assert len(routes) == 1, f"{method} {path}: {[r['name'] for r in routes]}"
    tags = routes[0]["tags"]
    # The implementer admits a manager wherever staff is (gateway/README.md); a human decision
    # on that reading of SAD 11.2 is pending, so it is tolerated here and nothing else is.
    tolerated = {MANAGER} if STAFF in callers else set()
    assert callers <= tags <= callers | tolerated, f"{method} {path}: {sorted(tags)}"


@pytest.mark.parametrize(("method", "path"), SAD_11_3)
def test_internal_and_health_paths_match_no_route(method: str, path: str) -> None:
    assert _matching(method, path) == []


def test_every_route_serves_some_sad_public_path() -> None:
    used = {route["name"] for method, path, _ in SAD_11_2 for route in _matching(method, path)}
    assert used == {route["name"] for route in _service_routes()}
