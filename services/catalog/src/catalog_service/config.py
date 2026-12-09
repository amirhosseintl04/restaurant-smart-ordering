"""Catalog-only environment variables (read from the environment, never a file).

`CATALOG_PROMOTION_EXPIRY_INTERVAL` seconds between promotion expiry checks (default 60).
`CATALOG_PUBLISH_ON_START` `true` publishes the menu events of all tenants at start (default false).
"""

import os

DEFAULT_EXPIRY_INTERVAL_S = 60.0


def expiry_interval_s(environ: dict[str, str] | None = None) -> float:
    value = (environ if environ is not None else os.environ).get(
        "CATALOG_PROMOTION_EXPIRY_INTERVAL"
    )
    if not value:
        return DEFAULT_EXPIRY_INTERVAL_S
    seconds = float(value)
    if seconds <= 0:
        raise ValueError("CATALOG_PROMOTION_EXPIRY_INTERVAL must be > 0")
    return seconds


def publish_on_start(environ: dict[str, str] | None = None) -> bool:
    value = (environ if environ is not None else os.environ).get("CATALOG_PUBLISH_ON_START", "")
    return value.strip().lower() in {"1", "true", "yes"}
