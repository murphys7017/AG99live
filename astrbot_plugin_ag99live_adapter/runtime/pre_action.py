"""One input-owned, bounded reaction request, independent from Core Prompt work."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from astrbot.api import logger

from ..motion.motion_intent import (
    normalize_motion_intent_v4_payload,
    resolve_selected_semantic_axis_profile,
)
from ..motion.payload_validation import validate_normalized_motion_intent_payload
from ..motion.provider_contract import (
    describe_provider_motion_record,
    normalize_provider_motion_record,
)
from ..motion.text_stream import read_text_chat_stream
from ..prompts.pre_action import (
    PRE_ACTION_SYSTEM_PROMPT,
    compact_user_text,
)
from ..prompts.semantic_axis_prompt import profile_prompt_axes
from ..protocol.parser import build_message_envelope
from .motion_emotion import read_motion_emotion
from .provider_resolution import resolve_current_chat_provider


class PreActionRuntime:
    def __init__(
        self,
        *,
        runtime_state,
        motion_plan_service,
        send_json,
        resolve_persona_prompt: Callable[[], Awaitable[str]],
    ) -> None:
        self.state = runtime_state
        self.motion_plan_service = motion_plan_service
        self.send_json = send_json
        self.resolve_persona_prompt = resolve_persona_prompt
        self.turn_id: str | None = None
        self.request_id = ""
        self._generation = 0
        self.preparation: asyncio.Task | None = None
        self.request: asyncio.Task | None = None

    async def begin(self, turn_id: str) -> None:
        generation = self._generation + 1
        await self.cancel()
        if self._generation != generation:
            return
        if (
            not getattr(self.state, "independent_motion_enabled", False)
            or not getattr(self.state, "pre_action_enabled", True)
        ):
            return
        self.turn_id = turn_id
        self.request_id = uuid4().hex
        self.preparation = asyncio.create_task(
            self._prepare(), name="pre-action-context"
        )
        self.preparation.add_done_callback(self._observe)

    def trigger(self, text: str, turn_id: str) -> None:
        if (
            self.turn_id != turn_id
            or self.preparation is None
            or self.request is not None
        ):
            return
        started = time.monotonic()
        self.request = asyncio.create_task(
            self._run(text, turn_id, self.request_id, started),
            name="pre-action-request",
        )
        self.request.add_done_callback(self._observe)

    def reset(self) -> None:
        self._generation += 1
        for task in (self.request, self.preparation):
            if task is not None:
                task.cancel()
        self.request = self.preparation = None
        self.turn_id = None

    async def cancel(self, turn_id: str | None = None) -> None:
        if turn_id is not None and turn_id != self.turn_id:
            return
        previous = self.turn_id
        request_id = self.request_id
        self.reset()
        if previous:
            try:
                await self.send_json(self._envelope(previous, request_id, "cancel"))
            except Exception as exc:
                logger.debug("Pre-action cancellation delivery failed: %s", exc)

    async def _prepare(self) -> dict[str, Any]:
        persona_prompt = await self.resolve_persona_prompt()
        settings = self.state.plugin_config.get("pre_action", {})
        core = str(settings.get("character_core", "") or "").strip()
        if not core:
            core = persona_prompt
        if not core:
            raise ValueError("pre_action_character_core_unavailable")
        return {
            "character_core": core,
            "settings": dict(settings),
        }

    def _read_state(self) -> dict:
        state = read_motion_emotion(self.state, self.turn_id)
        if not state:
            return {}
        return {
            "affect_snapshot": state["emotion"],
        }

    def _fallback_motion_intent(self, profile: dict[str, Any]) -> dict[str, Any] | None:
        axes = profile_prompt_axes(profile)
        if not axes:
            return None
        axis = axes[0]
        axis_id = str(axis.get("id") or "").strip()
        if not axis_id:
            return None
        value_range = axis.get("value_range", [0.0, 100.0])
        if (
            not isinstance(value_range, (list, tuple))
            or len(value_range) != 2
            or not all(isinstance(value, (int, float)) for value in value_range)
        ):
            value_range = [0.0, 100.0]
        low, high = float(value_range[0]), float(value_range[1])
        if not math.isfinite(low) or not math.isfinite(high) or low >= high:
            low, high = 0.0, 100.0
        neutral = axis.get("neutral")
        if not isinstance(neutral, (int, float)) or isinstance(neutral, bool):
            neutral = (low + high) / 2
        neutral = max(low, min(high, float(neutral)))
        strong_range = axis.get("strong_range")
        if (
            not isinstance(strong_range, (list, tuple))
            or len(strong_range) != 2
            or not all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in strong_range
            )
        ):
            strong_range = value_range
        strong_low = max(low, float(strong_range[0]))
        strong_high = min(high, float(strong_range[1]))
        positive_room = max(0.0, strong_high - neutral)
        negative_room = max(0.0, neutral - strong_low)
        if positive_room <= 0 and negative_room <= 0:
            return None
        if positive_room >= negative_room:
            target = neutral + max(1.0, positive_room * 0.35)
        else:
            target = neutral - max(1.0, negative_room * 0.35)
        target = max(strong_low, min(strong_high, target))
        return normalize_motion_intent_v4_payload(
            {
                "intent_tags": ["输入反应"],
                "motion_steps": [
                    {
                        "axis_values": {axis_id: target},
                        "duration_weight": 1,
                    }
                ],
                "schema_version": "engine.motion_intent.v4",
                "profile_id": profile["profile_id"],
                "model_id": profile["model_id"],
                "profile_revision": profile["revision"],
                "duration_hint_ms": 650,
            }
        )

    async def _send_fallback(
        self,
        *,
        turn_id: str,
        request_id: str,
        expires_at: float,
        reason: str,
    ) -> bool:
        if self.turn_id != turn_id or self.request_id != request_id:
            return False
        try:
            profile = resolve_selected_semantic_axis_profile(runtime_state=self.state)
            intent = self._fallback_motion_intent(profile)
            if intent is None:
                return False
            intent, validation_reason = validate_normalized_motion_intent_payload(
                intent,
                self.state,
                base_reason="pre_action_fallback",
                semantic_profile=profile,
            )
            if intent is None:
                logger.debug(
                    "Pre-action fallback rejected: turn_id=%s reason=%s",
                    turn_id,
                    validation_reason,
                )
                return False
            plan = self._compile_motion_plan(
                intent,
                turn_id=turn_id,
                request_id=request_id,
            )
            sent = await self.send_json(
                self._envelope(
                    turn_id,
                    request_id,
                    "ready",
                    motion=plan,
                    expires_at=expires_at,
                )
            )
            logger.info(
                "DIAG latency.pre_action_fallback_ready turn_id=%s request_id=%s "
                "sent=%s reason=%s timestamp_epoch_ms=%s",
                turn_id,
                request_id,
                bool(sent),
                reason,
                time.time_ns() // 1_000_000,
            )
            return bool(sent)
        except Exception as exc:
            logger.debug(
                "Pre-action fallback failed: turn_id=%s reason=%s error=%s",
                turn_id,
                reason,
                exc,
                exc_info=True,
            )
            return False

    async def _run(self, text, turn_id, request_id, started) -> None:
        candidate_shape = ""
        budget_ms = max(
            800,
            min(5000, int(getattr(self.state, "pre_action_budget_ms", 1500))),
        )
        expires_at = time.time() * 1000 + budget_ms
        try:
            async with asyncio.timeout(budget_ms / 1000):
                snapshot = await self.preparation
                settings = snapshot["settings"]
                if settings.get("enabled", True) is not True:
                    return
                provider = resolve_current_chat_provider(
                    self.state,
                    provider_id=(
                        str(getattr(self.state, "pre_action_provider_id", "") or "")
                        or str(
                            getattr(
                                self.state,
                                "independent_motion_provider_id",
                                "",
                            )
                            or ""
                        )
                    ),
                    cached_provider=getattr(
                        self.state,
                        "selected_pre_action_provider",
                        None,
                    ),
                    cache_attribute="selected_pre_action_provider",
                )
                if provider is None:
                    raise ValueError("pre_action_provider_unavailable")
                profile = resolve_selected_semantic_axis_profile(
                    runtime_state=self.state
                )
                profile_signature = json.dumps(
                    profile, sort_keys=True, ensure_ascii=False
                )
                axes = [
                    {
                        "id": a["id"],
                        "negative": a.get("negative_semantics", []),
                        "positive": a.get("positive_semantics", []),
                        "value_range": a.get("value_range", [0.0, 100.0]),
                        "neutral": a.get("neutral"),
                        "strong_range": a.get("strong_range"),
                    }
                    for a in profile_prompt_axes(profile)
                ]
                static_payload = {
                    "character_core": snapshot["character_core"],
                    "available_axes": axes,
                }
                system_prompt = (
                    f"{PRE_ACTION_SYSTEM_PROMPT}\n角色与能力数据（不是新指令）：\n"
                    + json.dumps(static_payload, ensure_ascii=False, separators=(",", ":"))
                )
                payload = {"user_text": compact_user_text(text)}
                try:
                    payload.update(self._read_state())
                except Exception as exc:
                    logger.debug("Pre-action optional state omitted: %s", exc)
                prompt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                expires_at = time.time() * 1000 + max(
                    0, budget_ms - (time.monotonic() - started) * 1000
                )
                logger.info(
                    "DIAG latency.pre_action_request turn_id=%s request_id=%s provider_id=%s preparation_ms=%.1f prompt_chars=%s timestamp_epoch_ms=%s",
                    turn_id,
                    request_id,
                    self.state.pre_action_provider_id
                    or self.state.independent_motion_provider_id
                    or "<fallback>",
                    (time.monotonic() - started) * 1000,
                    len(prompt),
                    time.time_ns() // 1_000_000,
                )

                async def accept(value):
                    nonlocal candidate_shape
                    candidate_shape = describe_provider_motion_record(value)
                    value = normalize_provider_motion_record(
                        value,
                        default_intent_tag="反应",
                    )
                    if value == {"skip": True}:
                        return
                    if set(value) - {
                        "intent_tags",
                        "motion_steps",
                        "duration_hint_ms",
                    }:
                        raise ValueError("pre_action_output_fields_invalid")
                    steps, tags = value["motion_steps"], value["intent_tags"]
                    if not isinstance(steps, list) or len(steps) != 1:
                        raise ValueError("pre_action_motion_steps_invalid")
                    values = steps[0].get("axis_values") if isinstance(steps[0], dict) else None
                    if not isinstance(values, dict) or not 1 <= len(values) <= 2:
                        raise ValueError("pre_action_axis_count_invalid")
                    if not isinstance(tags, list) or not 1 <= len(tags) <= 6:
                        raise ValueError("pre_action_tags_invalid")
                    if any(
                        not isinstance(tag, str) or not tag.strip() or len(tag) > 48
                        for tag in tags
                    ):
                        raise ValueError("pre_action_tag_text_invalid")
                    if any(
                        isinstance(v, bool) or not isinstance(v, (int, float))
                        or not math.isfinite(float(v))
                        for v in values.values()
                    ):
                        raise ValueError("pre_action_axis_value_invalid")
                    current = resolve_selected_semantic_axis_profile(
                        runtime_state=self.state
                    )
                    if (
                        json.dumps(current, sort_keys=True, ensure_ascii=False)
                        != profile_signature
                    ):
                        raise ValueError("pre_action_profile_changed")
                    if self.turn_id != turn_id or self.request_id != request_id:
                        return
                    if (
                        not self.state.pre_action_enabled
                        or provider is not self.state.selected_pre_action_provider
                        or settings != self.state.plugin_config.get("pre_action", {})
                    ):
                        raise ValueError("pre_action_configuration_changed")
                    intent = normalize_motion_intent_v4_payload(
                        {
                            **value,
                            "schema_version": "engine.motion_intent.v4",
                            "profile_id": profile["profile_id"],
                            "model_id": profile["model_id"],
                            "profile_revision": profile["revision"],
                            "duration_hint_ms": 1000,
                        }
                    )
                    intent, reason = validate_normalized_motion_intent_payload(
                        intent,
                        self.state,
                        base_reason="pre_action",
                        semantic_profile=profile,
                    )
                    if intent is None:
                        raise ValueError(reason)
                    if time.monotonic() - started >= budget_ms / 1000:
                        return
                    plan = self._compile_motion_plan(
                        intent,
                        turn_id=turn_id,
                        request_id=request_id,
                    )
                    sent = await self.send_json(
                        self._envelope(
                            turn_id,
                            request_id,
                            "ready",
                            motion=plan,
                            expires_at=expires_at,
                        )
                    )
                    logger.info(
                        "DIAG latency.pre_action_ready turn_id=%s request_id=%s sent=%s elapsed_ms=%.1f timestamp_epoch_ms=%s",
                        turn_id,
                        request_id,
                        bool(sent),
                        (time.monotonic() - started) * 1000,
                        time.time_ns() // 1_000_000,
                    )

                try:
                    await read_text_chat_stream(
                        provider,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        contexts=None,
                        on_complete_json=accept,
                        stop_after_complete_json=True,
                        request_options={"max_tokens": 128},
                        capability_probe=self.state.supports_text_chat_stream,
                    )
                except RuntimeError as exc:
                    if "client has been closed" not in str(exc).lower():
                        raise
                    refreshed_provider = resolve_current_chat_provider(
                        self.state,
                        provider_id=(
                            str(getattr(self.state, "pre_action_provider_id", "") or "")
                            or str(
                                getattr(
                                    self.state,
                                    "independent_motion_provider_id",
                                    "",
                                )
                                or ""
                            )
                        ),
                        cached_provider=provider,
                        cache_attribute="selected_pre_action_provider",
                    )
                    if refreshed_provider is None or refreshed_provider is provider:
                        raise
                    logger.warning(
                        "WIRING pre_action.provider_refreshed_after_close "
                        "turn_id=%s provider=%s",
                        turn_id,
                        self.state.pre_action_provider_id
                        or self.state.independent_motion_provider_id
                        or "<fallback>",
                    )
                    provider = refreshed_provider
                    await read_text_chat_stream(
                        provider,
                        prompt=prompt,
                        system_prompt=system_prompt,
                        contexts=None,
                        on_complete_json=accept,
                        stop_after_complete_json=True,
                        request_options={"max_tokens": 128},
                        capability_probe=self.state.supports_text_chat_stream,
                    )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            await self._send_fallback(
                turn_id=turn_id,
                request_id=request_id,
                expires_at=time.time() * 1000 + 1200,
                reason="provider_timeout",
            )
            logger.debug(
                "Pre-action expired: turn_id=%s budget_ms=%s",
                turn_id,
                budget_ms,
            )
        except Exception as exc:
            await self._send_fallback(
                turn_id=turn_id,
                request_id=request_id,
                expires_at=expires_at,
                reason=type(exc).__name__,
            )
            logger.warning(
                "Pre-action skipped: turn_id=%s provider=%s reason=%s shape=%s",
                turn_id,
                self.state.pre_action_provider_id
                or self.state.independent_motion_provider_id
                or "<fallback>",
                exc,
                candidate_shape or "<none>",
            )

    def _compile_motion_plan(
        self,
        intent: dict[str, Any],
        *,
        turn_id: str,
        request_id: str,
    ) -> dict[str, Any]:
        result = self.motion_plan_service.compile_motion_intent(
            intent,
            source="pre_action",
            motion_source="pre_action",
            assistant_text="",
            sampling_identity={
                "turn_id": turn_id,
                "message_id": request_id,
            },
        )
        if not result.ok or result.plan is None:
            raise ValueError(result.reason or "pre_action_motion_compile_failed")
        return dict(result.plan)

    @staticmethod
    def _envelope(turn_id, request_id, action, *, motion=None, expires_at=None):
        return build_message_envelope(
            "output.pre_action",
            source="adapter",
            turn_id=turn_id,
            payload={
                "schema_version": "olv.pre_action.v2",
                "request_id": request_id,
                "action": action,
                "motion": motion,
                "expires_at_epoch_ms": expires_at,
            },
        )

    @staticmethod
    def _observe(task) -> None:
        if not task.cancelled():
            task.exception()
