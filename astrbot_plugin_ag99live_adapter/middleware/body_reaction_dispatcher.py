from __future__ import annotations

from typing import Any

from astrbot.api import logger
from astrbot.core.interaction.reply_ready import (
    BodyReactionDeliveryTarget,
    BodyReactionRequest,
    ReplyReadyContext,
)

from ..runtime.plugin_runtime import ADAPTER_PLATFORM_NAME


class AG99liveBodyReactionDispatcher:
    plugin_id = "ag99live.persona_body_reaction"

    def __init__(self, context: Any) -> None:
        self._context = context

    def enqueue_reply_ready(self, reply_context: ReplyReadyContext) -> bool:
        if not isinstance(reply_context, ReplyReadyContext):
            return False
        adapters = getattr(
            getattr(self._context, "platform_manager", None),
            "platform_insts",
            (),
        )
        targets = []
        for adapter in adapters:
            try:
                if adapter.meta().name == ADAPTER_PLATFORM_NAME:
                    targets.append(adapter)
            except Exception:
                continue
        if len(targets) != 1:
            logger.info(
                "AG99live body reaction skipped: reason=%s adapter_count=%s "
                "source_turn_id=%s",
                "adapter_unavailable" if not targets else "adapter_ambiguous",
                len(targets),
                reply_context.source_turn_id,
            )
            return False

        adapter = targets[0]
        platform_id = str(getattr(adapter, "platform_id", "") or "").strip()
        session_id = str(getattr(adapter, "client_uid", "") or "").strip()
        if not platform_id or not session_id:
            return False
        request = BodyReactionRequest(
            reply_context=reply_context,
            delivery_target=BodyReactionDeliveryTarget(
                platform_id=platform_id,
                session_id=session_id,
            ),
        )
        submit = getattr(self._context, "enqueue_persona_body_reaction", None)
        return bool(callable(submit) and submit(request))
