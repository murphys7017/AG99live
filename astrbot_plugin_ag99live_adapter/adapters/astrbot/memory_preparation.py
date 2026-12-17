"""AstrBot Memory cache preparation for active audio capture."""

from __future__ import annotations

import inspect
from typing import Any

try:
    from astrbot.core.memory.config import get_memory_config
    from astrbot.core.memory.scope_context import resolve_memory_scope_context
    from astrbot.core.memory.service import get_memory_service
    from astrbot.core.memory.snapshot_builder import (
        memory_injection_to_snapshot_read_options,
    )
except ImportError:
    get_memory_config = None
    resolve_memory_scope_context = None
    get_memory_service = None
    memory_injection_to_snapshot_read_options = None


_MEMORY_PREPARATION_AVAILABLE = all(
    (
        get_memory_config,
        resolve_memory_scope_context,
        get_memory_service,
        memory_injection_to_snapshot_read_options,
    )
)


async def prepare_memory_cache(*, plugin_context: Any, event: Any) -> str:
    if not _MEMORY_PREPARATION_AVAILABLE:
        return "unsupported"

    umo = event.unified_msg_origin
    selection = plugin_context.astrbot_config_mgr.resolve_configuration_selection(umo)
    config = selection.runtime_config
    memory = get_memory_config(config, cache_key=selection.config_id)
    if not memory.enabled or not memory.injection.enabled:
        return "disabled"

    service = get_memory_service(config, cache_key=selection.config_id)
    await service.initialize()
    conversation_id = await plugin_context.conversation_manager.get_curr_conversation_id(umo)
    identity = None
    if service.identity_resolver is not None:
        resolved = service.identity_resolver.resolve_from_event(event)
        identity = await resolved if inspect.isawaitable(resolved) else resolved

    # Reuse formal collectors' caches without waiting for recall completion.
    await service.get_prompt_snapshot(
        umo=umo,
        conversation_id=conversation_id,
        read_options=memory_injection_to_snapshot_read_options(memory.injection),
        identity=identity,
        scope_context=resolve_memory_scope_context(event, identity) if identity else None,
    )
    return "ready"


__all__ = ["prepare_memory_cache"]
