from __future__ import annotations

from typing import Any

from astrbot.core.prompt.interfaces import PromptExtensionCollectorInterface

from ...features.contracts import FEATURE_PROMPT_MESSAGES_EXTRA_KEY


class FeaturePromptMessagesCollector(PromptExtensionCollectorInterface):
    """Render Adapter feature context as request-local Persona input."""

    @property
    def plugin_id(self) -> str:
        return "ag99live_feature_context"

    @property
    def prompt_message_targets(self) -> frozenset[str]:
        return frozenset({"persona"})

    @property
    def prompt_message_placement(self) -> str:
        return "after_user"

    async def collect(
        self,
        event: Any,
        plugin_context: Any,
        config: Any,
        provider_request: Any = None,
    ) -> list[Any]:
        del event, plugin_context, config, provider_request
        return []

    def collect_prompt_messages(
        self,
        event: Any,
        plugin_context: Any,
        *,
        target: str,
        context_view: str | None = None,
        provider_request: Any = None,
    ) -> list[dict[str, str]]:
        del plugin_context, target, context_view, provider_request
        get_extra = getattr(event, "get_extra", None)
        if not callable(get_extra):
            return []
        values = get_extra(FEATURE_PROMPT_MESSAGES_EXTRA_KEY, [])
        if not isinstance(values, list):
            return []
        messages = [
            value.strip()
            for value in values
            if isinstance(value, str) and value.strip()
        ]
        if not messages:
            return []
        return [{"role": "user", "content": "\n\n".join(messages)}]
