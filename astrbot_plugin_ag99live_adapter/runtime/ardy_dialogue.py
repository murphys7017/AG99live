from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from astrbot.api import logger

from ..middleware.interaction_motion.ardy_expression import (
    ArdyExpressionPlan,
    plan_ardy_expression,
)
from ..middleware.interaction_motion.independent import (
    _prepare_independent_motion_context,
    resolve_stream_motion_budget_seconds,
)
from ..motion.ardy import (
    ArdyMotionError,
    ArdyMotionSettings,
)
from ..motion.ardy.normalizer import normalize_ardy_chunk
from ..motion.ardy.semantic_intent import build_ardy_motion_intent
from ..motion.motion_intent import resolve_selected_semantic_axis_profile
from .persona_lifecycle import (
    PersonaExpressionFrame,
    PersonaTtsBinding,
)
from .provider_resolution import resolve_current_chat_provider


@dataclass(frozen=True, slots=True)
class _DialogueMaterial:
    intent: dict[str, Any] | None
    failure_reason: str = ""


class ArdyDialogue:
    """Turn-scoped planner that joins ARDY body output with model face output."""

    def __init__(
        self,
        *,
        runtime_state: Any,
        adapter: Any,
        profile: Mapping[str, Any] | None,
        settings: ArdyMotionSettings | None,
        settings_error: str,
        capture_error: str,
    ) -> None:
        self._runtime_state = runtime_state
        self._adapter = adapter
        self._profile = deepcopy(dict(profile)) if isinstance(profile, Mapping) else None
        self._settings = settings
        self._settings_error = settings_error
        self._capture_error = capture_error
        self._results: dict[
            tuple[str, str, int], asyncio.Future[_DialogueMaterial]
        ] = {}
        self._bindings: dict[
            tuple[str, str, int], PersonaTtsBinding
        ] = {}
        self._context_task: asyncio.Task[Any] | None = None

    @classmethod
    def capture(cls, adapter: Any) -> ArdyDialogue | None:
        runtime_state = getattr(adapter, "runtime_state", None)
        config = getattr(runtime_state, "plugin_config", None)
        raw = config.get("ardy_motion") if isinstance(config, Mapping) else None
        if not isinstance(raw, Mapping) or raw.get("dialogue_mode") != "ardy_body":
            return None

        profile: Mapping[str, Any] | None = None
        capture_error = ""
        try:
            profile = resolve_selected_semantic_axis_profile(
                runtime_state=runtime_state,
                require_prompt_axes=False,
            )
        except Exception as exc:  # noqa: BLE001 - New mode settles as a failed material.
            capture_error = f"ardy_profile_unavailable:{type(exc).__name__}"

        try:
            settings = ArdyMotionSettings.from_mapping({
                **raw,
                # dialogue_mode is the explicit opt-in for this route;
                # enabled remains the independent Motion Lab preview switch.
                "enabled": True,
            })
            settings_error = ""
        except ArdyMotionError as exc:
            settings = None
            settings_error = str(exc)

        return cls(
            runtime_state=runtime_state,
            adapter=adapter,
            profile=profile,
            settings=settings,
            settings_error=settings_error,
            capture_error=capture_error,
        )

    def bind(self, binding: PersonaTtsBinding, _result: Any) -> None:
        identity = binding.identity
        key = (
            identity.turn.turn_id,
            identity.persona_result_id,
            identity.segment_index,
        )
        existing = self._bindings.get(key)
        if existing is not None and existing != binding:
            logger.warning(
                "ARDY segment binding rejected turn_id=%s persona_result_id=%s "
                "segment_index=%s reason=conflict",
                *key,
            )
            return
        self._bindings[key] = binding

    async def generate(
        self,
        event: Any,
        bundle: Any,
        result_state: Any,
        expression_frames: Sequence[PersonaExpressionFrame],
    ) -> dict[int, _DialogueMaterial]:
        turn_id = str(result_state.turn.turn_id)
        result_id = str(result_state.persona_result_id)
        frame_items = tuple(
            frame
            for frame in expression_frames
            if isinstance(frame, PersonaExpressionFrame)
        )
        if not frame_items:
            return {}

        result_futures = {
            frame.identity.segment_index: self._future(
                turn_id,
                result_id,
                frame.identity.segment_index,
            )
            for frame in frame_items
        }
        try:
            if self._capture_error:
                raise ArdyMotionError(self._capture_error)
            if self._profile is None:
                raise ArdyMotionError("ardy_profile_unavailable")

            provider_id = str(
                getattr(self._runtime_state, "independent_motion_provider_id", "") or ""
            ).strip()
            provider = resolve_current_chat_provider(
                self._runtime_state,
                provider_id=provider_id,
                cached_provider=getattr(
                    self._runtime_state,
                    "selected_independent_motion_provider",
                    None,
                ),
                cache_attribute="selected_independent_motion_provider",
            )
            if provider is None:
                raise ArdyMotionError("ardy_expression_provider_unavailable")

            # ARDY plans natural human movement. The profile-to-model mapper
            # adapts that movement to the selected character afterward.
            budget_seconds = resolve_stream_motion_budget_seconds(
                self._runtime_state,
                event=event,
            )
            if budget_seconds <= 0:
                raise ArdyMotionError("ardy_expression_budget_expired")
            if self._context_task is None:
                self._context_task = asyncio.create_task(
                    _prepare_independent_motion_context(event, bundle),
                    name=f"ag99live-ardy-context-{turn_id[:10]}",
                )
            prepared_context = await asyncio.wait_for(
                asyncio.shield(self._context_task),
                timeout=budget_seconds,
            )

            async def plan_one(
                frame: PersonaExpressionFrame,
            ) -> tuple[int, ArdyExpressionPlan]:
                index = frame.identity.segment_index
                try:
                    async with concurrency_gate:
                        plan = await plan_ardy_expression(
                            provider=provider,
                            prepared_context=prepared_context,
                            profile=self._profile or {},
                            assistant_text=frame.speech or "",
                            segment_intent={
                                "actions": list(frame.actions),
                                "tendency": dict(frame.tendency),
                            },
                            timeout_seconds=budget_seconds,
                            expression_intensity_settings=getattr(
                                self._runtime_state,
                                "expression_intensity_settings",
                                None,
                            ),
                            capability_probe=self._runtime_state.supports_text_chat_stream,
                            turn_id=turn_id,
                            segment_index=index,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - Settle this segment independently.
                    reason = _reason(exc)
                    logger.warning(
                        "ARDY segment generation failed turn_id=%s "
                        "persona_result_id=%s segment_index=%s reason=%s",
                        turn_id,
                        result_id,
                        index,
                        reason,
                    )
                    plan = ArdyExpressionPlan(None, [], reason, reason)
                return index, plan

            try:
                configured_concurrency = int(
                    getattr(self._runtime_state, "independent_motion_max_concurrency", 4)
                )
            except (TypeError, ValueError):
                configured_concurrency = 4
            concurrency = max(1, min(configured_concurrency, 8))
            if not bool(
                getattr(self._runtime_state, "independent_motion_parallel", False)
            ):
                concurrency = 1
            concurrency_gate = asyncio.Semaphore(concurrency)

            tasks = [
                asyncio.create_task(
                    plan_one(frame),
                    name=(
                        f"ag99live-ardy-expression-{result_id[:10]}-"
                        f"{frame.identity.segment_index}"
                    ),
                )
                for frame in frame_items
                if frame.speech and frame.speech.strip()
            ]
            planned: dict[int, tuple[PersonaExpressionFrame, ArdyExpressionPlan]] = {}
            if tasks:
                completed = await asyncio.gather(*tasks, return_exceptions=True)
                for value in completed:
                    if isinstance(value, asyncio.CancelledError):
                        raise value
                    if isinstance(value, BaseException):
                        logger.warning(
                            "ARDY segment generation failed turn_id=%s "
                            "persona_result_id=%s error=%s",
                            turn_id,
                            result_id,
                            value,
                        )
                        continue
                    index, plan = value
                    planned[index] = (
                        next(
                            frame
                            for frame in frame_items
                            if frame.identity.segment_index == index
                        ),
                        plan,
                    )

            # Planning may run in parallel, but ARDY body generation must be
            # submitted as one ordered session. Otherwise each Persona segment
            # can reset the CLI or interleave with another turn before its
            # predecessor has established the continuous pose history.
            body_indexes: list[int] = []
            body_requests: list[tuple[str, str]] = []
            body_features: dict[int, Any] = {}
            body_errors: dict[int, str] = {}
            for index in sorted(planned):
                plan = planned[index][1]
                if plan.body_error or plan.body_prompt is None:
                    continue
                if self._settings_error:
                    body_errors[index] = self._settings_error[:512]
                elif self._settings is None or not self._settings.enabled:
                    body_errors[index] = "ardy_motion_disabled"
                else:
                    body_indexes.append(index)
                    body_requests.append((plan.body_prompt, uuid4().hex))

            if body_requests:
                try:
                    client = getattr(self._adapter, "ardy_service", None)
                    if client is None:
                        raise ArdyMotionError("ardy_service_client_unavailable")
                    sequence_results = await client.generate_sequence(
                        body_requests,
                        self._settings,
                    )
                    if len(sequence_results) != len(body_indexes):
                        raise ArdyMotionError("ardy_service_sequence_result_invalid")
                    for index, result in zip(
                        body_indexes,
                        sequence_results,
                        strict=True,
                    ):
                        if isinstance(result, BaseException):
                            body_errors[index] = _reason(result)[:512]
                            continue
                        try:
                            body_features[index] = normalize_ardy_chunk(result)
                            logger.debug(
                                "ARDY body sequence chunk turn_id=%s "
                                "persona_result_id=%s segment_index=%s "
                                "start_frame=%s",
                                turn_id,
                                result_id,
                                index,
                                result.get("start_frame"),
                            )
                        except Exception as exc:  # noqa: BLE001 - Settle this segment.
                            body_errors[index] = _reason(exc)[:512]
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - Body is optional material.
                    reason = _reason(exc)[:512]
                    for index in body_indexes:
                        body_errors[index] = reason

            for index, (frame, plan) in sorted(planned.items()):
                future = result_futures[index]
                try:
                    material = await self._materialize(
                        plan,
                        index=index,
                        turn_id=turn_id,
                        result_id=result_id,
                        tendency=frame.tendency,
                        body_features=body_features.get(index),
                        body_error=body_errors.get(index, ""),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - Settle this segment independently.
                    reason = _reason(exc)
                    logger.warning(
                        "ARDY segment materialization failed turn_id=%s "
                        "persona_result_id=%s segment_index=%s reason=%s",
                        turn_id,
                        result_id,
                        index,
                        reason,
                    )
                    material = self._failed_material(reason)
                if not future.done():
                    future.set_result(material)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - A failed new mode never falls back.
            reason = _reason(exc)
            logger.warning(
                "ARDY dialogue generation failed turn_id=%s persona_result_id=%s reason=%s",
                turn_id,
                result_id,
                reason,
            )
            for future in result_futures.values():
                if not future.done():
                    future.set_result(self._failed_material(reason))
        finally:
            for future in result_futures.values():
                if not future.done():
                    future.set_result(self._failed_material("ardy_generation_incomplete"))
        return {
            index: future.result()
            for index, future in result_futures.items()
            if future.done() and not future.cancelled()
        }

    async def take(
        self,
        *,
        turn_id: str,
        message_id: str,
        segment_index: int,
        persona_result_id: str | None,
    ) -> dict[str, Any]:
        normalized_turn_id = str(turn_id or "").strip()
        normalized_message_id = str(message_id or "").strip()
        normalized_result_id = str(persona_result_id or "").strip()
        if (
            not normalized_turn_id
            or not normalized_message_id
            or not normalized_result_id
            or type(segment_index) is not int
            or segment_index < 0
        ):
            return self._material_payload(
                self._failed_material("ardy_segment_identity_invalid")
            )

        key = (normalized_turn_id, normalized_result_id, segment_index)
        binding = self._bindings.get(key)
        if (
            binding is None
            or binding.identity.segment_message_id != normalized_message_id
        ):
            return self._material_payload(
                self._failed_material("ardy_tts_binding_identity_mismatch")
            )

        try:
            material = await asyncio.wait_for(
                asyncio.shield(self._future(*key)),
                timeout=self._take_timeout_seconds(segment_index),
            )
        except TimeoutError:
            material = self._failed_material("ardy_generation_timeout")
        return self._material_payload(material)

    async def _materialize(
        self,
        plan: ArdyExpressionPlan,
        *,
        index: int,
        turn_id: str,
        result_id: str,
        tendency: Mapping[str, Any],
        body_features: Any | None,
        body_error: str,
    ) -> _DialogueMaterial:
        normalized_body_error = str(body_error or plan.body_error or "")[:512]

        face_error = plan.face_error[:512] if plan.face_error else ""
        intent = None
        failure_reason = ""
        if body_features is not None or (plan.face_steps and not face_error):
            try:
                intent = build_ardy_motion_intent(
                    profile=self._profile or {},
                    body_features=body_features,
                    face_steps=plan.face_steps if not face_error else (),
                    angle_mapping_scale=(
                        self._settings.angle_mapping_scale
                        if self._settings is not None
                        else 1.0
                    ),
                    tendency=tendency,
                    expression_intensity_settings=getattr(
                        self._runtime_state, "expression_intensity_settings", None,
                    ),
                )
            except (TypeError, ValueError, KeyError) as exc:
                failure_reason = f"ardy_motion_intent_invalid:{type(exc).__name__}"
        elif normalized_body_error or face_error:
            failure_reason = normalized_body_error or face_error

        if normalized_body_error or face_error or failure_reason:
            logger.warning(
                "ARDY segment material settled turn_id=%s persona_result_id=%s "
                "segment_index=%s body_reason=%s face_reason=%s intent_reason=%s",
                turn_id,
                result_id,
                index,
                normalized_body_error,
                face_error,
                failure_reason,
            )
        return _DialogueMaterial(
            intent=intent,
            failure_reason=(
                failure_reason
                or (normalized_body_error if intent is None else "")
            ),
        )

    def _future(
        self,
        turn_id: str,
        result_id: str,
        segment_index: int,
    ) -> asyncio.Future[_DialogueMaterial]:
        key = (turn_id, result_id, segment_index)
        future = self._results.get(key)
        if future is None:
            future = asyncio.get_running_loop().create_future()
            self._results[key] = future
        return future

    def _take_timeout_seconds(self, segment_index: int) -> float:
        provider_budget = max(
            1.0,
            min(
                float(
                    getattr(
                        self._runtime_state,
                        "independent_motion_segment_timeout_seconds",
                        5.0,
                    )
                    or 5.0
                ),
                60.0,
            ),
        )
        service_budget = (
            float(self._settings.timeout_seconds)
            if self._settings is not None
            else 120.0
        )
        try:
            concurrency = int(
                getattr(self._runtime_state, "independent_motion_max_concurrency", 4)
            )
        except (TypeError, ValueError):
            concurrency = 4
        concurrency = max(1, min(concurrency, 8))
        if not bool(getattr(self._runtime_state, "independent_motion_parallel", False)):
            concurrency = 1
        queued_segments = segment_index + 1
        provider_batches = (queued_segments + concurrency - 1) // concurrency
        return max(
            30.0,
            provider_budget
            + provider_batches * provider_budget
            + queued_segments * (service_budget + 5.0)
            + 5.0,
        )

    def _failed_material(self, reason: str) -> _DialogueMaterial:
        normalized = str(reason or "ardy_generation_failed")[:512]
        return _DialogueMaterial(intent=None, failure_reason=normalized)

    @staticmethod
    def _material_payload(material: _DialogueMaterial) -> dict[str, Any]:
        return {
            "intent": deepcopy(material.intent),
            "failure_reason": material.failure_reason,
        }


def _reason(exc: BaseException) -> str:
    value = str(exc).strip()
    if value:
        return value[:512]
    return f"ardy_generation_failed:{type(exc).__name__}"


__all__ = ["ArdyDialogue"]
