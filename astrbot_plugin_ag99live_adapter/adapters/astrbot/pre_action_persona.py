"""Resolve and project AstrBot Persona data for the pre-action runtime."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def _fallback_persona_motion_prompt(prompt: str) -> str:
    relation_headings = {"身份与关系", "关系", "对话关系"}
    retained: list[str] = []
    skip_relation = False
    for raw_line in str(prompt or "").splitlines():
        line = raw_line.strip()
        if line in relation_headings:
            skip_relation = True
            continue
        if line and not line.startswith(("-", "•")):
            skip_relation = False
        if not skip_relation:
            retained.append(raw_line)
    return "\n".join(retained).strip()


async def resolve_pre_action_persona_prompt(
    *,
    plugin_context: Any,
    build_event: Callable[[], Any],
) -> str:
    try:
        from astrbot.core.persona_resolution import resolve_event_persona
    except ImportError:
        resolve_event_persona = None
    try:
        from astrbot.core.prompt.persona_segments import build_persona_motion_prompt
    except ImportError:
        build_persona_motion_prompt = _fallback_persona_motion_prompt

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
    if resolve_event_persona is not None:
        resolution = await resolve_event_persona(
            event=event,
            persona_manager=plugin_context.persona_manager,
            conversation_persona_id=getattr(conversation, "persona_id", None),
            provider_settings=config.get("provider_settings", {}),
        )
        persona = resolution.persona or {}
    else:
        legacy_resolver = getattr(
            getattr(plugin_context, "persona_manager", None),
            "resolve_selected_persona",
            None,
        )
        if not callable(legacy_resolver):
            raise RuntimeError("pre_action_persona_resolution_unavailable")
        legacy = await legacy_resolver(
            event=event,
            umo=umo,
            conversation=conversation,
            provider_settings=config.get("provider_settings", {}),
        )
        persona = (
            legacy[1]
            if isinstance(legacy, tuple) and isinstance(legacy[1], dict)
            else legacy if isinstance(legacy, dict) else {}
        )

    return build_persona_motion_prompt(str(persona.get("prompt", "") or ""))


__all__ = ["resolve_pre_action_persona_prompt"]
