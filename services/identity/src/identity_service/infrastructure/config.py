"""Settings of the Identity service, read from the environment only (SAD 12.3).

The service caches its own loader instead of `platform_lib.settings.get_settings`, so its
settings never mix with another member's in a shared test process.
"""

from functools import lru_cache

from platform_lib.settings import ServiceSettings


@lru_cache(maxsize=1)
def get_settings() -> ServiceSettings:
    return ServiceSettings()  # type: ignore[call-arg]  # filled from the environment
