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
    generate_body_track,
    resolve_body_capabilities,
)
from ..motion.motion_intent import resolve_selected_semantic_axis_profile
from .plugin_runtime import get_persisted_desktop_settings
from .provider_resolution import resolve_current_chat_provider
from .persona_lifecycle import (
    PersonaExpressionFrame,
    PersonaTtsBinding,
)


@dataclass(frozen=True, slots=True)
class _DialogueMaterial:
    body: dict[str, Any]
    face: dict[str, Any]
    profile: dict[str, Any] | None
    settings_snapshot: dict[str, Any]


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
        face_settings_error: str,
        settings_snapshot: Mapping[str, Any],
        capture_error: str,
    ) -> None:
        self._runtime_state = runtime_state
        self._adapter = adapter
        self._profile = deepcopy(dict(profile)) if isinstance(profile, Mapping) else None
        self._settings = settings
        self._settings_error = settings_error
        self._face_settings_error = face_settings_error
        self._settings_snapshot = deepcopy(dict(settings_snapshot))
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

        settings_snapshot: Mapping[str, Any] = {}
        try:
            settings_snapshot = get_persisted_desktop_settings(
                str(getattr(adapter, "platform_id", "") or "")
            )
            face_settings_error = ""
        except Exception as exc:  # noqa: BLE001 - Face compilation will settle failed.
            face_settings_error = f"motion_settings_unavailable:{type(exc).__name__}"

        return cls(
            runtime_state=runtime_state,
            adapter=adapter,
            profile=profile,
            settings=settings,
            settings_error=settings_error,
            face_settings_error=face_settings_error,
            settings_snapshot=settings_snapshot,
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

            try:
                body_capabilities = resolve_body_capabilities(self._profile)
            except ArdyMotionError as exc:
                body_capabilities = []
                body_capability_error = str(exc)
            else:
                body_capability_error = ""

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

            async def generate_one(
                frame: PersonaExpressionFrame,
            ) -> tuple[int, _DialogueMaterial]:
                index = frame.identity.segment_index
                future = result_futures[index]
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
                            body_capabilities=body_capabilities,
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
                        if body_capability_error and not plan.body_error:
                            plan = ArdyExpressionPlan(
                                plan.body_prompt,
                                plan.face_steps,
                                body_capability_error,
                                plan.face_error,
                            )
                        material = await self._materialize(
                            plan,
                            index=index,
                            turn_id=turn_id,
                            result_id=result_id,
                            body_capabilities=body_capabilities,
                            tendency=frame.tendency,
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
                    material = self._failed_material(reason)

                if not future.done():
                    future.set_result(material)
                return index, material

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
                    generate_one(frame),
                    name=(
                        f"ag99live-ardy-expression-{result_id[:10]}-"
                        f"{frame.identity.segment_index}"
                    ),
                )
                for frame in frame_items
                if frame.speech and frame.speech.strip()
            ]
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
                    index, material = value
                    future = result_futures[index]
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
        body_capabilities: Sequence[str],
        tendency: Mapping[str, Any],
    ) -> _DialogueMaterial:
        if plan.body_error:
            body = {"state": "failed", "reason": plan.body_error[:512]}
        elif plan.body_prompt is None:
            body = {"state": "absent"}
        elif not body_capabilities:
            body = {"state": "failed", "reason": "ardy_body_capabilities_unavailable"}
        elif self._settings_error:
            body = {"state": "failed", "reason": self._settings_error[:512]}
        elif self._settings is None or not self._settings.enabled:
            body = {"state": "failed", "reason": "ardy_motion_disabled"}
        else:
            try:
                client = getattr(self._adapter, "ardy_service", None)
                if client is None:
                    raise ArdyMotionError("ardy_service_client_unavailable")
                track = await generate_body_track(
                    client,
                    plan.body_prompt,
                    self._settings,
                    self._profile or {},
                    request_id=uuid4().hex,
                )
                body = {"state": "present", "track": track}
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - Face may still be delivered.
                body = {"state": "failed", "reason": _reason(exc)[:512]}

        if plan.face_error:
            face = {"state": "failed", "reason": plan.face_error[:512]}
        elif not plan.face_steps:
            face = {"state": "absent"}
        elif self._face_settings_error:
            face = {
                "state": "failed",
                "reason": self._face_settings_error[:512],
            }
        else:
            face = {
                "state": "present",
                "steps": deepcopy(plan.face_steps),
                "tendency": deepcopy(dict(tendency)),
            }

        if body["state"] == "failed" or face["state"] == "failed":
            logger.warning(
                "ARDY segment material settled turn_id=%s persona_result_id=%s "
                "segment_index=%s body_state=%s face_state=%s body_reason=%s face_reason=%s",
                turn_id,
                result_id,
                index,
                body["state"],
                face["state"],
                body.get("reason", ""),
                face.get("reason", ""),
            )
        return _DialogueMaterial(
            body=body,
            face=face,
            profile=deepcopy(self._profile),
            settings_snapshot=deepcopy(self._settings_snapshot),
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
        return _DialogueMaterial(
            body={"state": "failed", "reason": normalized},
            face={"state": "failed", "reason": normalized},
            profile=deepcopy(self._profile),
            settings_snapshot=deepcopy(self._settings_snapshot),
        )

    @staticmethod
    def _material_payload(material: _DialogueMaterial) -> dict[str, Any]:
        face = material.face
        return {
            "body": deepcopy(material.body),
            "face": deepcopy(face),
            "profile": deepcopy(material.profile),
            "settings_snapshot": deepcopy(material.settings_snapshot),
        }


def _reason(exc: BaseException) -> str:
    value = str(exc).strip()
    if value:
        return value[:512]
    return f"ardy_generation_failed:{type(exc).__name__}"


__all__ = ["ArdyDialogue"]
