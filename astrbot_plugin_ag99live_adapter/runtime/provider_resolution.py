"""Resolve live AstrBot Provider instances at request boundaries."""

from __future__ import annotations

from typing import Any


def resolve_current_chat_provider(
    runtime_state: Any,
    *,
    provider_id: str,
    cached_provider: Any | None,
    cache_attribute: str | None = None,
) -> Any | None:
    """Return the current Provider object for ``provider_id``.

    AstrBot may hot-reload a Provider and close the old HTTP client while the
    AG99live runtime is still alive. RuntimeState owns the host-specific lookup
    and updates its compatibility cache when the live object changes. Small
    test doubles and older hosts keep the previous cached-object behavior.
    """

    resolver = getattr(runtime_state, "resolve_current_chat_provider", None)
    if not callable(resolver):
        return cached_provider
    return resolver(
        provider_id,
        cached_provider=cached_provider,
        cache_attribute=cache_attribute,
    )


__all__ = ["resolve_current_chat_provider"]
