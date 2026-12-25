"""Resolve and project AstrBot Persona data for the pre-action runtime."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from astrbot.core.persona_resolution import resolve_event_persona
from astrbot.core.prompt.persona_segments import build_persona_motion_prompt


async def resolve_pre_action_persona_prompt(
    *,
    plugin_context: Any,
    build_event: Callable[[], Any],
) -> str:
    event = build_event()
    umo = event.unified_msg_origin
    selection = plugin_context.astrbot_config_mgr.resolve_configuration_selection(umo)
    config = selection.runtime_config
    manager = plugin_context.conversation_manager
    conversation_id = await manager.get_curr_conversation_id(umo)
    conversation = (
        await manager.get_conversation(umo, conversation_id)
        if conversation_id
        else None
    )
    resolution = await resolve_event_persona(
        event=event,
        persona_manager=plugin_context.persona_manager,
        conversation_persona_id=getattr(conversation, "persona_id", None),
        provider_settings=config.get("provider_settings", {}),
    )
    persona = resolution.persona or {}

    return build_persona_motion_prompt(str(persona.get("prompt", "") or ""))


__all__ = ["resolve_pre_action_persona_prompt"]
