import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.message_components import Plain
from astrbot.api.star import Context, Star

from .adapters.astrbot.lifecycle_bridge import AstrBotLifecycleBridge
from .middleware import register_ag99live_interaction_contributors
from .motion.observation import resolve_persona_motion_source_route
from .motion.output_sanitizer import (
    contains_hidden_output_markup,
    sanitize_assistant_output_segment_text,
    sanitize_assistant_output_text,
)
from .runtime.adapter_event_context import resolve_adapter_event_context
from .runtime.persona_lifecycle import (
    PersonaExpressionFrame,
    PersonaTurnIdentity,
)

_PERSONA_STREAM_PARENT_MESSAGE_ID_EXTRA = (
    "_interaction_persona_stream_parent_message_id"
)


def _resolve_persona_stream_parent_message_id(
    event: AstrMessageEvent,
    fallback_message_id: str,
) -> str:
    get_extra = getattr(event, "get_extra", None)
    if callable(get_extra):
        configured = str(
            get_extra(_PERSONA_STREAM_PARENT_MESSAGE_ID_EXTRA, "") or ""
        ).strip()
        if configured:
            return configured
    return fallback_message_id


def _optional_tts_state_hook():
    hook = getattr(filter, "on_tts_state_changed", None)
    if callable(hook):
        return hook()

    def _identity(handler):
        return handler

    return _identity


def _optional_persona_expression_hook():
    hook = getattr(filter, "on_persona_expression_result", None)
    if callable(hook):
        try:
            return hook(persona_segment_stream_safe=True)
        except TypeError:
            return hook()

    def _identity(handler):
        return handler

    return _identity


def _optional_persona_stream_finished_hook():
    hook = getattr(filter, "on_persona_expression_stream_finished", None)
    if callable(hook):
        try:
            return hook(persona_segment_stream_safe=True)
        except TypeError:
            return hook()

    def _identity(handler):
        return handler

    return _identity


def _optional_persona_segment_ready_hook():
    hook = getattr(filter, "on_persona_expression_segment_ready", None)
    if callable(hook):
        try:
            return hook(persona_segment_stream_safe=True)
        except TypeError:
            return hook()

    def _identity(handler):
        return handler

    return _identity


def _optional_persona_segment_intent_ready_hook():
    hook = getattr(filter, "on_persona_expression_segment_intent_ready", None)
    if callable(hook):
        try:
            return hook(persona_segment_stream_safe=True)
        except TypeError:
            return hook()

    def _identity(handler):
        return handler

    return _identity


def _optional_decorating_result_hook():
    hook = getattr(filter, "on_decorating_result", None)
    if not callable(hook):
        return lambda handler: handler
    try:
        return hook(persona_segment_stream_safe=True)
    except TypeError:
        return hook()


class MyPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        from .runtime.plugin_runtime import (
            prune_retired_plugin_config_fields,
            set_plugin_config,
            set_plugin_context,
        )
        from .adapters.astrbot.paths import get_astrbot_config_dir

        self.context = context
        self.config = config if config is not None else {}
        self._independent_motion_tasks: set[asyncio.Task] = set()

        _configure_noisy_loggers()
        removed_config_fields = prune_retired_plugin_config_fields(self.config)
        if removed_config_fields:
            save_config = getattr(self.config, "save_config", None)
            if callable(save_config):
                save_config()
            logger.info(
                "Removed retired AG99live adapter config fields: %s",
                ",".join(sorted(removed_config_fields)),
            )
        set_plugin_context(context)
        set_plugin_config(
            self.config,
            default_config_dir=get_astrbot_config_dir(),
        )

        from .platform_adapter import OLVPetPlatformAdapter  # noqa: F401

        independent_motion_config = self.config.get("independent_motion", {})
        independent_motion_enabled = bool(
            independent_motion_config.get("enabled", False)
            if isinstance(independent_motion_config, dict)
            else False
        )
        contributors_registered = register_ag99live_interaction_contributors(
            context,
            persona_effect_enabled=not independent_motion_enabled,
        )
        self._enhanced_interaction_unavailable = not contributors_registered
        logger.debug(
            "WIRING interaction.plugin_initialized contributors_registered=%s "
            "enhanced_interaction_unavailable=%s "
            "context_type=%s",
            contributors_registered,
            self._enhanced_interaction_unavailable,
            type(context).__name__,
        )
        from .web_control import register_web_control_page

        self._web_control_page_registered = register_web_control_page(context, self)
        if self._enhanced_interaction_unavailable:
            logger.info(
                "AG99live enhanced interaction is unavailable; "
                "motion generation and performance curves are disabled."
            )

    async def initialize(self) -> None:
        from .runtime.desktop_capture import DesktopCaptureRuntime
        from .runtime.desktop_presence_capture import DesktopPresenceCaptureRuntime

        self._desktop_capture = DesktopCaptureRuntime(self.context)
        self._desktop_capture.start()
        self._desktop_presence_capture = DesktopPresenceCaptureRuntime(self.context)
        self._desktop_presence_capture.start()

    @_optional_decorating_result_hook()
    async def sanitize_hidden_output_markup(
        self,
        event: AstrMessageEvent,
    ) -> None:
        if str(event.get_platform_name() or "").strip() != "olv_pet_adapter":
            return

        result = event.get_result()
        if result is None or not isinstance(result.chain, list) or not result.chain:
            return

        original_plain_texts: list[str] = []
        changed = False
        for component in result.chain:
            if not isinstance(component, Plain):
                continue
            text = str(getattr(component, "text", "") or "").strip()
            if not text:
                continue
            original_plain_texts.append(text)
            if not contains_hidden_output_markup(text):
                continue
            component.text = sanitize_assistant_output_text(text)
            changed = True

        raw_reply_text = "\n".join(original_plain_texts).strip()
        if changed and raw_reply_text:
            resolve_adapter_event_context(event).set_raw_reply_text(
                event,
                raw_reply_text,
            )
            logger.debug(
                "WIRING assistant_output_normalized=true platform=%s raw_len=%s",
                event.get_platform_name(),
                len(raw_reply_text),
            )

    @_optional_tts_state_hook()
    async def handle_tts_generation_state(
        self,
        event: AstrMessageEvent,
        state: Any,
    ) -> None:
        if self._enhanced_interaction_unavailable:
            return
        if str(event.get_platform_name() or "").strip() != "olv_pet_adapter":
            return
        if state.stage != "interaction.outbound_tts":
            return
        await self._publish_tts_lifecycle_event(event, state)
        self._record_persona_tts_identity(event, state)
        if state.status == "succeeded":
            logger.info(
                "DIAG latency.tts_material_ready turn_id=%s persona_result_id=%s "
                "segment_index=%s message_id=%s tts_request_id=%s timestamp_epoch_ms=%s",
                state.turn_id or "<missing>",
                getattr(state, "persona_result_id", None) or "<missing>",
                getattr(state, "persona_segment_index", None),
                state.message_id or "<missing>",
                state.tts_request_id or "<missing>",
                time.time_ns() // 1_000_000,
            )
            return
        if state.status not in {"requested", "generating"}:
            return

        from .middleware.interaction_motion import (
            start_deferred_performance_curve_request,
        )

        start_deferred_performance_curve_request(
            event,
            turn_id=state.turn_id,
            message_id=state.message_id,
            tts_request_id=state.tts_request_id,
            external_correlation_id=state.external_correlation_id,
            stage=state.stage,
            status=state.status,
            parent_message_id=getattr(state, "parent_message_id", None),
            persona_result_id=getattr(state, "persona_result_id", None),
            persona_segment_index=getattr(state, "persona_segment_index", None),
            persona_segment_count=getattr(state, "persona_segment_count", None),
        )

    @staticmethod
    async def _publish_tts_lifecycle_event(
        event: AstrMessageEvent,
        state: Any,
    ) -> None:
        await AstrBotLifecycleBridge.publish_tts_state(event, state)

    @staticmethod
    async def _publish_motion_lifecycle_event(
        event: AstrMessageEvent,
        *,
        request_id: str,
        turn_id: str | None,
        message_id: str | None,
        payload: Mapping[str, Any] | None,
        reason: str | None,
        origin: str = "turn",
    ) -> None:
        await AstrBotLifecycleBridge.publish_motion_state(
            event,
            request_id=request_id,
            turn_id=turn_id,
            message_id=message_id,
            payload=payload,
            reason=reason,
            origin=origin,
        )

    @staticmethod
    def _record_persona_tts_identity(
        event: AstrMessageEvent,
        state: Any,
    ) -> None:
        if getattr(event, "adapter", None) is None:
            return
        from .middleware.interaction_motion.shared import _resolve_motion_runtime_bundle
        from .motion.observation import (
            record_persona_motion_sample,
            resolve_persona_core_turn_id,
            resolve_persona_delivery_mode,
            resolve_persona_motion_source_route,
        )

        bundle = _resolve_motion_runtime_bundle(event)
        if bundle is None:
            return
        delivery_mode = resolve_persona_delivery_mode(event)
        if delivery_mode == "M2_olv_incremental":
            return

        turn_id = str(getattr(state, "turn_id", "") or "").strip()
        persona_result_id = str(
            getattr(state, "persona_result_id", "") or ""
        ).strip()
        message_id = str(getattr(state, "message_id", "") or "").strip()
        tts_request_id = str(
            getattr(state, "tts_request_id", "") or ""
        ).strip()
        segment_index = getattr(state, "persona_segment_index", None)
        segment_count = getattr(state, "persona_segment_count", None)
        if (
            not turn_id
            or not persona_result_id
            or not message_id
            or not tts_request_id
            or type(segment_index) is not int
            or segment_index < 0
            or type(segment_count) is not int
            or segment_count <= segment_index
        ):
            return

        runtime_state = bundle.runtime_state
        source_route = resolve_persona_motion_source_route(
            event,
            runtime_state,
        )
        if source_route is None:
            return
        result_state = runtime_state.persona_sessions.get_result(
            PersonaTurnIdentity(turn_id),
            persona_result_id,
        )
        segment_state = (
            result_state.segments.get(segment_index)
            if result_state is not None
            else None
        )
        persona_segment: dict[str, Any] = {"speech_state": "identity_only"}
        if segment_state is not None:
            if isinstance(segment_state.speech, str):
                persona_segment["speech"] = segment_state.speech
                persona_segment["speech_state"] = (
                    "ready" if segment_state.speech_ready else "not_yet_ready"
                )
            if segment_state.intent_ready:
                persona_segment["actions"] = list(segment_state.actions)
                persona_segment["tendency"] = dict(segment_state.tendency)

        get_extra = getattr(event, "get_extra", None)
        user_text = (
            get_extra("ag99live_original_message_str", "")
            if callable(get_extra)
            else ""
        ) or getattr(event, "message_str", "") or ""
        record_persona_motion_sample(
            getattr(runtime_state, "motion_lab_recorder", None),
            turn_id=turn_id,
            core_turn_id=resolve_persona_core_turn_id(event),
            delivery_turn_id=resolve_adapter_event_context(event).delivery_turn_id,
            persona_result_id=persona_result_id,
            segment_index=segment_index,
            segment_count=segment_count,
            segment_message_id=message_id,
            source_route=source_route,
            delivery_mode=delivery_mode,
            record_stage="segment_identity",
            record_key=f"segment-identity:{message_id}",
            input_context={
                "user_text": str(user_text),
                "capture_kind": "core_tts_identity_snapshot",
                "provider_prompt_available": False,
            },
            persona_segment=persona_segment,
            motion={
                "status": "tts_identity_observed",
                "tts_request_id": tts_request_id,
                "tts_state": str(getattr(state, "status", "") or "unknown"),
            },
        )

    @_optional_persona_segment_intent_ready_hook()
    async def handle_persona_expression_segment_intent_ready(
        self,
        event: AstrMessageEvent,
        *,
        turn_id: str,
        persona_result_id: str,
        segment_index: int,
        message_id: str,
        actions: Any,
        tendency: Any,
        turn_action: Any = None,
        execution_surface: str | None = None,
    ) -> None:
        del turn_action, execution_surface
        event_context = resolve_adapter_event_context(event)
        if (
            self._enhanced_interaction_unavailable
            or str(event.get_platform_name() or "").strip() != "olv_pet_adapter"
            or not event_context.persona_segment_stream_active
            or event_context.agent_stop_requested
        ):
            return
        from .middleware.interaction_motion.independent import (
            IndependentMotionResult,
            _prepare_independent_motion_context,
            await_with_hard_deadline,
            generate_independent_motion,
            persona_motion_phase,
            resolve_stream_motion_budget_seconds,
        )
        from .middleware.interaction_motion.shared import _resolve_motion_runtime_bundle

        def motion_budget_seconds() -> float:
            try:
                return resolve_stream_motion_budget_seconds(
                    bundle.runtime_state, event=event
                )
            except TypeError as exc:
                if "unexpected keyword argument" not in str(exc):
                    raise
                return resolve_stream_motion_budget_seconds(bundle.runtime_state)

        bundle = _resolve_motion_runtime_bundle(event)
        if (
            bundle is None
            or resolve_persona_motion_source_route(
                event,
                bundle.runtime_state,
                capture_if_missing=True,
            )
            != "independent_motion"
        ):
            return
        request = event.get_extra("provider_request")
        phase = persona_motion_phase(request)
        if phase is None:
            return
        normalized_turn_id = str(turn_id or "").strip()
        normalized_result_id = str(persona_result_id or "").strip()
        normalized_segment_id = str(message_id or "").strip()
        normalized_parent_id = _resolve_persona_stream_parent_message_id(
            event,
            normalized_segment_id,
        )
        if (
            not normalized_turn_id
            or normalized_turn_id != event_context.core_turn_id
            or not normalized_result_id
            or not normalized_segment_id
            or not normalized_parent_id
            or type(segment_index) is not int
            or segment_index < 0
        ):
            return

        turn_identity = PersonaTurnIdentity(normalized_turn_id)
        expression_frame = PersonaExpressionFrame.from_values(
            turn=turn_identity,
            persona_result_id=normalized_result_id,
            segment_index=segment_index,
            segment_message_id=normalized_segment_id,
            phase=phase,
            intent_ready=True,
            actions=actions,
            tendency=tendency,
        )
        registry = bundle.runtime_state.persona_sessions
        parallel = bool(
            getattr(bundle.runtime_state, "independent_motion_parallel", False)
        )
        try:
            max_concurrency = max(
                1,
                min(
                    int(
                        getattr(
                            bundle.runtime_state,
                            "independent_motion_max_concurrency",
                            4,
                        )
                    ),
                    8,
                ),
            )
        except (TypeError, ValueError):
            max_concurrency = 4
        result_state = registry.session(
            expression_frame.identity.turn
        ).result(
            normalized_result_id,
            phase=expression_frame.phase,
            parent_message_id=normalized_parent_id,
            parallel=parallel,
            max_concurrency=max_concurrency,
        )
        if segment_index != len(result_state.segments):
            return
        loop = asyncio.get_running_loop()
        try:
            segment_state = result_state.bind_expression(expression_frame)
        except (ValueError, RuntimeError) as exc:
            logger.warning(
                "WIRING independent_motion.intent_rejected reason=%s turn_id=%s "
                "persona_result_id=%s segment_index=%s",
                exc,
                normalized_turn_id,
                normalized_result_id,
                segment_index,
            )
            return
        if segment_state.result_future is None:
            segment_state.result_future = loop.create_future()
        segment_state.final_future = segment_state.result_future
        if segment_state.preview_future is None:
            segment_state.preview_future = loop.create_future()

        # The intent hook can arrive before Core has produced the segment
        # speech. Unless explicitly enabled, defer Provider generation to the
        # segment-ready hook so the action model sees the actual speech and can
        # choose motion_steps from the completed phrase.
        if not bool(
            getattr(
                bundle.runtime_state,
                "independent_motion_stream_preview_enabled",
                False,
            )
        ):
            logger.debug(
                "WIRING independent_motion.intent_preview_deferred "
                "turn_id=%s persona_result_id=%s segment_index=%s reason=segment_speech_not_ready",
                normalized_turn_id,
                normalized_result_id,
                segment_index,
            )
            return

        if not isinstance(result_state.preview_context_task, asyncio.Task):
            async def _prepare_preview_context() -> Any:
                try:
                    return await await_with_hard_deadline(
                        _prepare_independent_motion_context(
                            event,
                            bundle,
                        ),
                        motion_budget_seconds(),
                        background_tasks=result_state.tasks,
                    )
                except asyncio.TimeoutError:
                    logger.debug(
                        "WIRING independent_motion.intent_preview_context_timeout "
                        "turn_id=%s persona_result_id=%s",
                        normalized_turn_id,
                        normalized_result_id,
                    )
                    return None
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "WIRING independent_motion.intent_preview_context_failed "
                        "turn_id=%s persona_result_id=%s error=%s",
                        normalized_turn_id,
                        normalized_result_id,
                        exc,
                        exc_info=True,
                    )
                    return None

            context_task = asyncio.create_task(
                _prepare_preview_context(),
                name=f"ag99live-persona-stream-preview-context-{normalized_result_id[:12]}",
            )
            result_state.preview_context_task = context_task
            result_state.tasks.add(context_task)
            self._independent_motion_tasks.add(context_task)
            context_task.add_done_callback(result_state.tasks.discard)
            context_task.add_done_callback(self._independent_motion_tasks.discard)
            registry.register_result_task(
                PersonaTurnIdentity(normalized_turn_id),
                normalized_result_id,
                context_task,
            )

        async def _generate_preview() -> None:
            current_task = asyncio.current_task()
            result: IndependentMotionResult | None = None
            wait_stage = "context"
            try:
                provider = getattr(bundle.runtime_state, "selected_independent_motion_provider", None)
                if provider is None:
                    result = IndependentMotionResult("", None, "provider_unavailable", 0)
                else:
                    timeout_seconds = motion_budget_seconds()
                    deadline = loop.time() + timeout_seconds
                    prepared_context = None
                    context_task = result_state.preview_context_task
                    if isinstance(context_task, asyncio.Task):
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            raise asyncio.TimeoutError
                        prepared_context = await await_with_hard_deadline(
                            asyncio.shield(context_task),
                            remaining,
                            background_tasks=result_state.tasks,
                        )
                    if prepared_context is None:
                        result = IndependentMotionResult(
                            "", None, "motion_context_unavailable", 0
                        )
                    else:
                        wait_stage = "concurrency_gate"
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            raise asyncio.TimeoutError
                        acquired = False
                        try:
                            await asyncio.wait_for(
                                result_state.concurrency_gate.acquire(),
                                timeout=remaining,
                            )
                            acquired = True
                            remaining = deadline - loop.time()
                            if remaining <= 0:
                                raise asyncio.TimeoutError
                            call = generate_independent_motion(
                                event,
                                bundle,
                                provider=provider,
                                assistant_text="",
                                segment_intent={
                                    "actions": list(segment_state.actions),
                                    "tendency": dict(segment_state.tendency),
                                },
                                prepared_context=prepared_context,
                                persona_result_id=normalized_result_id,
                                segment_index=segment_index,
                                segment_message_id=normalized_segment_id,
                                shadow_tasks=self._independent_motion_tasks,
                            )
                            wait_stage = "provider"
                            result = await await_with_hard_deadline(
                                call,
                                remaining,
                                background_tasks=result_state.tasks,
                            )
                        finally:
                            if acquired:
                                result_state.concurrency_gate.release()
            except asyncio.TimeoutError:
                logger.warning(
                    "DIAG motion.generation_deadline_exhausted turn_id=%s "
                    "persona_result_id=%s segment_index=%s stage=%s timestamp_epoch_ms=%s",
                    normalized_turn_id,
                    normalized_result_id,
                    segment_index,
                    wait_stage,
                    time.time_ns() // 1_000_000,
                )
                result = IndependentMotionResult("", None, "motion_timeout", 0)
            except Exception as exc:  # noqa: BLE001
                logger.debug("WIRING independent_motion.intent_preview_failed error=%s", exc, exc_info=True)
                result = IndependentMotionResult("", None, "segment_generation_failed", 0)
            finally:
                if result is not None and segment_state.preview_future is not None:
                    candidate = segment_state.record_motion_candidate(
                        "segment_preview", result
                    )
                    if not segment_state.preview_future.done():
                        segment_state.preview_future.set_result(result)
                    logger.debug(
                        "WIRING independent_motion.preview_candidate_ready "
                        "turn_id=%s persona_result_id=%s segment_index=%s revision=%s",
                        normalized_turn_id,
                        normalized_result_id,
                        segment_index,
                        candidate.revision,
                    )
                if result is not None:
                    await self._publish_motion_lifecycle_event(
                        event,
                        request_id=f"motion:{normalized_result_id}:{segment_index}",
                        turn_id=normalized_turn_id,
                        message_id=normalized_segment_id,
                        payload=result.motion_payload,
                        reason=result.reason,
                    )
                publish_motion = getattr(
                    event,
                    "publish_interaction_incremental_motion",
                    None,
                )
                if result is not None and callable(publish_motion):
                    try:
                        await publish_motion(
                            persona_result_id=normalized_result_id,
                            segment_index=segment_index,
                            motion_payload=result.motion_payload,
                            reason=result.reason or "motion_payload_missing",
                            final=False,
                        )
                    except Exception:  # noqa: BLE001 - optional motion cannot stop dialogue.
                        logger.debug(
                            "WIRING independent_motion.incremental_publish_failed "
                            "turn_id=%s segment_index=%s",
                            normalized_turn_id,
                            segment_index,
                            exc_info=True,
                        )
                if isinstance(current_task, asyncio.Task):
                    result_state.tasks.discard(current_task)

        preview_task = asyncio.create_task(
            _generate_preview(),
            name=f"ag99live-persona-stream-intent-{normalized_result_id[:10]}-{segment_index}",
        )
        segment_state.preview_task = preview_task
        result_state.tasks.add(preview_task)
        self._independent_motion_tasks.add(preview_task)
        preview_task.add_done_callback(result_state.tasks.discard)
        preview_task.add_done_callback(self._independent_motion_tasks.discard)
        registry.register_result_task(
            PersonaTurnIdentity(normalized_turn_id),
            normalized_result_id,
            preview_task,
        )

    @_optional_persona_segment_ready_hook()
    async def handle_persona_expression_segment_ready(
        self,
        event: AstrMessageEvent,
        *,
        turn_id: str,
        persona_result_id: str,
        segment_index: int,
        message_id: str,
        segment: Any,
        turn_action: Any = None,
        execution_surface: str | None = None,
    ) -> None:
        del turn_action, execution_surface
        event_context = resolve_adapter_event_context(event)
        if (
            self._enhanced_interaction_unavailable
            or str(event.get_platform_name() or "").strip() != "olv_pet_adapter"
            or not event_context.persona_segment_stream_active
        ):
            return
        if event_context.agent_stop_requested:
            return

        from .middleware.interaction_motion.independent import (
            IndependentMotionResult,
            _prepare_independent_motion_context,
            await_with_hard_deadline,
            generate_independent_motion_for_segments,
            persona_motion_phase,
            resolve_stream_motion_budget_seconds,
        )
        from .middleware.interaction_motion.shared import (
            _resolve_motion_runtime_bundle,
        )
        from .motion.observation import resolve_persona_motion_source_route

        def motion_budget_seconds() -> float:
            try:
                return resolve_stream_motion_budget_seconds(
                    bundle.runtime_state, event=event
                )
            except TypeError as exc:
                if "unexpected keyword argument" not in str(exc):
                    raise
                return resolve_stream_motion_budget_seconds(bundle.runtime_state)

        bundle = _resolve_motion_runtime_bundle(event)
        if (
            bundle is None
            or resolve_persona_motion_source_route(
                event,
                bundle.runtime_state,
                capture_if_missing=True,
            )
            != "independent_motion"
        ):
            return
        normalized_turn_id = str(turn_id or "").strip()
        normalized_result_id = str(persona_result_id or "").strip()
        normalized_segment_id = str(message_id or "").strip()
        normalized_parent_id = _resolve_persona_stream_parent_message_id(
            event,
            normalized_segment_id,
        )
        if (
            not normalized_turn_id
            or normalized_turn_id != event_context.core_turn_id
            or not normalized_result_id
            or not normalized_segment_id
            or not normalized_parent_id
            or type(segment_index) is not int
            or segment_index < 0
        ):
            logger.warning(
                "WIRING independent_motion.stream_segment_rejected "
                "reason=identity_invalid turn_id=%s persona_result_id=%s "
                "segment_index=%s action=continue_core_dialogue",
                normalized_turn_id or "<missing>",
                normalized_result_id or "<missing>",
                segment_index,
            )
            return

        request = event.get_extra("provider_request")
        phase = persona_motion_phase(request)
        if phase is None:
            return
        if isinstance(segment, Mapping):
            speech = str(segment.get("speech") or "")
            raw_actions = segment.get("actions")
            raw_tendency = segment.get("tendency")
        else:
            speech = str(getattr(segment, "speech", "") or "")
            raw_actions = getattr(segment, "actions", ())
            raw_tendency = getattr(segment, "tendency", {})
        speech = sanitize_assistant_output_segment_text(speech)
        actions = list(raw_actions) if isinstance(raw_actions, (list, tuple)) else []
        tendency = dict(raw_tendency) if isinstance(raw_tendency, Mapping) else {}
        expression_frame = PersonaExpressionFrame.from_values(
            turn=PersonaTurnIdentity(normalized_turn_id),
            persona_result_id=normalized_result_id,
            segment_index=segment_index,
            segment_message_id=normalized_segment_id,
            phase=phase,
            speech=speech,
            actions=actions,
            tendency=tendency,
        )

        registry = bundle.runtime_state.persona_sessions
        parallel = bool(
            getattr(bundle.runtime_state, "independent_motion_parallel", False)
        )
        try:
            max_concurrency = max(
                1,
                min(
                    int(
                        getattr(
                            bundle.runtime_state,
                            "independent_motion_max_concurrency",
                            4,
                        )
                    ),
                    8,
                ),
            )
        except (TypeError, ValueError):
            max_concurrency = 4
        result_state = registry.session(expression_frame.identity.turn).result(
            normalized_result_id,
            phase=expression_frame.phase,
            parent_message_id=normalized_parent_id,
            parallel=parallel,
            max_concurrency=max_concurrency,
        )
        if result_state.phase != phase:
            logger.warning(
                "WIRING independent_motion.stream_segment_rejected "
                "reason=stream_identity_conflict turn_id=%s "
                "persona_result_id=%s segment_index=%s "
                "action=continue_core_dialogue",
                normalized_turn_id,
                normalized_result_id,
                segment_index,
            )
            return

        if segment_index != result_state.next_segment_index:
            logger.warning(
                "WIRING independent_motion.stream_segment_rejected "
                "reason=segment_index_nonsequential turn_id=%s "
                "persona_result_id=%s segment_index=%s expected_index=%s "
                "action=continue_core_dialogue",
                normalized_turn_id,
                normalized_result_id,
                segment_index,
                result_state.next_segment_index,
            )
            return
        result_state.next_segment_index += 1
        try:
            segment_state = result_state.bind_expression(expression_frame)
        except (ValueError, RuntimeError) as exc:
            logger.warning(
                "WIRING independent_motion.stream_segment_rejected "
                "reason=%s turn_id=%s persona_result_id=%s segment_index=%s",
                exc,
                normalized_turn_id,
                normalized_result_id,
                segment_index,
            )
            return

        from .motion.observation import (
            record_persona_motion_sample,
            resolve_persona_core_turn_id,
            resolve_persona_delivery_mode,
        )

        delivery_mode = resolve_persona_delivery_mode(event)
        if delivery_mode == "M2_olv_incremental":
            from .middleware.interaction_motion.independent import _dialogue_text

            current_user_text = str(getattr(event, "message_str", "") or "")
            record_persona_motion_sample(
                getattr(bundle.runtime_state, "motion_lab_recorder", None),
                turn_id=normalized_turn_id,
                core_turn_id=resolve_persona_core_turn_id(event),
                delivery_turn_id=resolve_adapter_event_context(event).delivery_turn_id,
                persona_result_id=normalized_result_id,
                segment_index=segment_index,
                segment_count=None,
                segment_message_id=normalized_segment_id,
                source_route="independent_motion",
                delivery_mode=delivery_mode,
                record_stage="persona_segment_ready",
                record_key=f"segment-ready:{normalized_segment_id}",
                input_context={
                    "user_text": _dialogue_text(current_user_text),
                    "capture_kind": "persona_segment_completion_snapshot",
                    "provider_prompt_available": False,
                },
                persona_segment={
                    "speech": speech,
                    "actions": actions,
                    "tendency": tendency,
                    "speech_state": "ready",
                },
                motion={
                    "status": "not_attached",
                    "reason": "persona_segment_completion_snapshot",
                },
            )

        result_future = segment_state.result_future
        if result_future is None:
            result_future = asyncio.get_running_loop().create_future()
            segment_state.result_future = result_future
        segment_state.final_future = result_future
        if segment_state.deadline is None:
            segment_state.deadline = (
                asyncio.get_running_loop().time() + motion_budget_seconds()
            )
        if segment_state.final_task is not None:
            # Segment-ready can be replayed by Core. Keep one final request per
            # segment while allowing an earlier preview candidate to remain
            # available to the incremental motion stream.
            return
        context_task = result_state.context_task
        if not isinstance(context_task, asyncio.Task):
            async def _prepare_context():
                try:
                    context_preparation = _prepare_independent_motion_context(
                        event, bundle
                    )
                    return await await_with_hard_deadline(
                        context_preparation,
                        motion_budget_seconds(),
                        background_tasks=result_state.tasks,
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "WIRING independent_motion.stream_context_timeout "
                        "turn_id=%s persona_result_id=%s",
                        normalized_turn_id,
                        normalized_result_id,
                    )
                    return None
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "WIRING independent_motion.stream_context_unavailable "
                        "turn_id=%s persona_result_id=%s error=%s",
                        normalized_turn_id,
                        normalized_result_id,
                        exc,
                        exc_info=True,
                    )
                    return None

            context_task = asyncio.create_task(
                _prepare_context(),
                name=f"ag99live-persona-stream-context-{normalized_result_id[:12]}",
            )
            result_state.context_task = context_task
            result_state.tasks.add(context_task)

        segment_intent = {
            "actions": list(segment_state.actions),
            "tendency": dict(segment_state.tendency),
        }

        async def _generate_segment() -> None:
            current_task = asyncio.current_task()
            result = None

            def preview_fallback(reason: str) -> IndependentMotionResult:
                candidate = segment_state.motion_candidates.get("segment_preview")
                preview_result = candidate.result if candidate is not None else None
                payload = getattr(preview_result, "motion_payload", None)
                if payload is not None:
                    return IndependentMotionResult(
                        assistant_text=speech,
                        motion_payload=payload,
                        reason=f"preview_fallback:{reason}",
                        image_count=int(
                            getattr(preview_result, "image_count", 0) or 0
                        ),
                    )
                return IndependentMotionResult(
                    assistant_text=speech,
                    motion_payload=None,
                    reason=reason,
                    image_count=0,
                )

            try:
                deadline = segment_state.deadline
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                async with asyncio.timeout(remaining), result_state.concurrency_gate:
                    context_timed_out = False
                    try:
                        deadline = segment_state.deadline
                        remaining = (
                            deadline - asyncio.get_running_loop().time()
                            if isinstance(deadline, (int, float))
                            else motion_budget_seconds()
                        )
                        if remaining <= 0:
                            raise asyncio.TimeoutError
                        prepared_context = await await_with_hard_deadline(
                            asyncio.shield(context_task),
                            remaining,
                            background_tasks=result_state.tasks,
                        )
                    except asyncio.TimeoutError:
                        prepared_context = None
                        context_timed_out = True
                    except Exception:  # noqa: BLE001
                        prepared_context = None
                    if prepared_context is None:
                        result = preview_fallback(
                            "motion_timeout"
                            if context_timed_out
                            else "motion_context_unavailable"
                        )
                    else:
                        remaining = deadline - asyncio.get_running_loop().time()
                        if remaining <= 0:
                            raise asyncio.TimeoutError
                        result_map = await await_with_hard_deadline(
                            generate_independent_motion_for_segments(
                                event,
                                bundle,
                                speech_segments=("",) * segment_index + (speech,),
                                segment_intents=({},) * segment_index + (segment_intent,),
                                parallel=result_state.parallel,
                                tasks=result_state.tasks,
                                persona_result_id=normalized_result_id,
                                prepared_context=prepared_context,
                                shadow_tasks=self._independent_motion_tasks,
                            ),
                            remaining,
                            background_tasks=result_state.tasks,
                        )
                        result = result_map.get(segment_index)
                        if result is None:
                            result = preview_fallback(
                                "independent_segment_result_missing"
                            )
            except asyncio.TimeoutError:
                result = preview_fallback("motion_timeout")
            except asyncio.CancelledError:
                if not result_future.done():
                    result_future.cancel()
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "WIRING independent_motion.stream_segment_failed "
                    "turn_id=%s persona_result_id=%s segment_index=%s error=%s",
                    normalized_turn_id,
                    normalized_result_id,
                    segment_index,
                    exc,
                    exc_info=True,
                )
                result = preview_fallback("segment_generation_failed")
            finally:
                if result is not None and result.motion_payload is None:
                    fallback = preview_fallback(result.reason)
                    if fallback.motion_payload is not None:
                        result = fallback
                if result is not None:
                    candidate = segment_state.record_motion_candidate(
                        "speech_final", result
                    )
                    if not result_future.done():
                        result_future.set_result(result)
                    logger.debug(
                        "WIRING independent_motion.final_candidate_ready "
                        "turn_id=%s persona_result_id=%s segment_index=%s revision=%s",
                        normalized_turn_id,
                        normalized_result_id,
                        segment_index,
                        candidate.revision,
                    )
                if result is not None:
                    await self._publish_motion_lifecycle_event(
                        event,
                        request_id=f"motion:{normalized_result_id}:{segment_index}",
                        turn_id=normalized_turn_id,
                        message_id=normalized_segment_id,
                        payload=result.motion_payload,
                        reason=result.reason,
                    )
                publish_motion = getattr(
                    event,
                    "publish_interaction_incremental_motion",
                    None,
                )
                if result is not None and callable(publish_motion):
                    try:
                        await publish_motion(
                            persona_result_id=normalized_result_id,
                            segment_index=segment_index,
                            motion_payload=result.motion_payload,
                            reason=result.reason or "motion_payload_missing",
                        )
                    except Exception:  # noqa: BLE001 - optional motion cannot stop dialogue.
                        logger.debug(
                            "WIRING independent_motion.incremental_publish_failed "
                            "turn_id=%s segment_index=%s",
                            normalized_turn_id,
                            segment_index,
                            exc_info=True,
                        )
                if isinstance(current_task, asyncio.Task):
                    result_state.tasks.discard(current_task)

        generation_task = asyncio.create_task(
            _generate_segment(),
            name=(
                f"ag99live-persona-stream-motion-{normalized_result_id[:10]}-"
                f"{segment_index}"
            ),
        )
        segment_state.final_task = generation_task
        if not registry.register_result_task(
            PersonaTurnIdentity(normalized_turn_id),
            normalized_result_id,
            generation_task,
        ):
            generation_task.cancel()
            if not result_future.done():
                result_future.set_result(
                    IndependentMotionResult(
                        assistant_text=speech,
                        motion_payload=None,
                        reason="task_tracking_unavailable",
                        image_count=0,
                    )
                )
            return
        self._independent_motion_tasks.add(generation_task)
        generation_task.add_done_callback(self._independent_motion_tasks.discard)
        # Let the generation task get scheduled before returning control to
        # Core's segment delivery/TTS consumer.  The task still waits for the
        # shared context snapshot before entering the Provider call.
        await asyncio.sleep(0)

    @_optional_persona_stream_finished_hook()
    async def handle_persona_expression_stream_finished(
        self,
        event: AstrMessageEvent,
        *,
        turn_id: str,
        persona_result_id: str,
        message_id: str,
        segment_count: int,
        status: str,
        failure_reason: str | None = None,
    ) -> None:
        if str(event.get_platform_name() or "").strip() != "olv_pet_adapter":
            return
        mark_finished = getattr(event, "mark_persona_stream_finished", None)
        if not callable(mark_finished):
            logger.warning(
                "WIRING persona_stream_terminal_unavailable turn_id=%s "
                "persona_result_id=%s",
                turn_id or "<missing>",
                persona_result_id or "<missing>",
            )
            return
        try:
            mark_finished(
                turn_id=turn_id,
                persona_result_id=persona_result_id,
                message_id=message_id,
                segment_count=segment_count,
                status=status,
                failure_reason=failure_reason,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "WIRING persona_stream_terminal_rejected turn_id=%s "
                "persona_result_id=%s segment_count=%s status=%s reason=%s "
                "failure_reason=%s",
                turn_id or "<missing>",
                persona_result_id or "<missing>",
                segment_count,
                status,
                exc,
                failure_reason or "<none>",
                exc_info=True,
            )
            # Closing delivery must still run so the desktop receives a failure
            # terminal while retaining the segments it has already accepted.
            event.record_persona_stream_failure(f"persona_stream_terminal_rejected:{exc}")

    @_optional_persona_expression_hook()
    async def handle_persona_expression_result(
        self,
        event: AstrMessageEvent,
        result: Any,
    ) -> None:
        if self._enhanced_interaction_unavailable:
            return
        if str(event.get_platform_name() or "").strip() != "olv_pet_adapter":
            return

        from .middleware.interaction_motion.independent import (
            PERSONA_RESULT_ID_METADATA_KEY,
        )

        event_context = resolve_adapter_event_context(event)
        result_metadata = getattr(result, "metadata", None)
        persona_result_id = str(
            result_metadata.get(PERSONA_RESULT_ID_METADATA_KEY)
            if isinstance(result_metadata, dict)
            else ""
        ).strip()
        raw_segments = getattr(result, "segments", ())
        if persona_result_id:
            logger.info(
                "DIAG latency.persona_result_ready turn_id=%s persona_result_id=%s "
                "segment_count=%s timestamp_epoch_ms=%s",
                event_context.core_turn_id or "<missing>",
                persona_result_id,
                len(raw_segments),
                time.time_ns() // 1_000_000,
            )

        if event_context.persona_segment_stream_active:
            return

        from .middleware.interaction_motion.independent import (
            generate_independent_motion_for_segments,
            persona_motion_phase,
        )
        from .middleware.interaction_motion.shared import (
            _resolve_motion_runtime_bundle,
        )
        from .motion.observation import resolve_persona_motion_source_route

        bundle = _resolve_motion_runtime_bundle(event)
        if bundle is not None:
            source_route = resolve_persona_motion_source_route(
                event,
                bundle.runtime_state,
                capture_if_missing=True,
            )
            if source_route != "independent_motion" and persona_result_id:
                for index, raw_segment in enumerate(raw_segments):
                    actions = getattr(raw_segment, "actions", ())
                    tendency = getattr(raw_segment, "tendency", {})
                    await self._publish_motion_lifecycle_event(
                        event,
                        request_id=f"persona:{persona_result_id}:{index}",
                        turn_id=event_context.core_turn_id,
                        message_id=(
                            str(getattr(raw_segment, "message_id", "") or "").strip()
                            or None
                        ),
                        payload={
                            "actions": list(actions)
                            if isinstance(actions, (list, tuple))
                            else [],
                            "tendency": dict(tendency)
                            if isinstance(tendency, Mapping)
                            else {},
                        },
                        reason=None,
                    )
            if (
                source_route == "independent_motion"
            ):
                turn_id = event_context.core_turn_id
                if not turn_id:
                    logger.warning(
                        "WIRING independent_motion.segment_generation_skipped "
                        "reason=turn_id_missing"
                    )
                    return
                request = event.get_extra("provider_request")
                phase = persona_motion_phase(request)
                if phase is None or event_context.agent_stop_requested:
                    return
                if not persona_result_id:
                    logger.warning(
                        "WIRING independent_motion.segment_generation_skipped "
                        "reason=persona_result_id_missing turn_id=%s",
                        turn_id,
                    )
                    return
                speech_segments = tuple(
                    sanitize_assistant_output_segment_text(
                        str(getattr(segment, "speech", "") or "")
                    )
                    for segment in raw_segments
                )
                if not any(speech.strip() for speech in speech_segments):
                    return

                sessions = bundle.runtime_state.persona_sessions
                result_state = sessions.session(PersonaTurnIdentity(turn_id)).result(
                    persona_result_id,
                    phase=phase,
                    parallel=bool(
                        getattr(
                            bundle.runtime_state,
                            "independent_motion_parallel",
                            False,
                        )
                    ),
                    max_concurrency=max(
                        1,
                        min(
                            int(
                                getattr(
                                    bundle.runtime_state,
                                    "independent_motion_max_concurrency",
                                    4,
                                )
                            ),
                            8,
                        ),
                    ),
                )
                result_state.set_expected_segment_count(len(speech_segments))
                expression_frames: list[PersonaExpressionFrame] = []
                for index, speech in enumerate(speech_segments):
                    raw_segment = raw_segments[index]
                    actions = getattr(raw_segment, "actions", ())
                    tendency = getattr(raw_segment, "tendency", {})
                    expression_frame = PersonaExpressionFrame.from_values(
                        turn=result_state.turn,
                        persona_result_id=persona_result_id,
                        segment_index=index,
                        segment_count=len(speech_segments),
                        phase=phase,
                        speech=speech,
                        actions=actions,
                        tendency=tendency,
                    )
                    expression_frames.append(expression_frame)
                    try:
                        segment_state = result_state.bind_expression(expression_frame)
                    except (ValueError, RuntimeError) as exc:
                        logger.warning(
                            "WIRING independent_motion.result_segment_rejected "
                            "reason=%s turn_id=%s persona_result_id=%s segment_index=%s",
                            exc,
                            turn_id,
                            persona_result_id,
                            index,
                        )
                        return
                    if speech.strip() and segment_state.result_future is None:
                        segment_state.result_future = (
                            asyncio.get_running_loop().create_future()
                        )

                async def _generate_for_persona_result():
                    generation_task = asyncio.current_task()
                    try:
                        result_map = await generate_independent_motion_for_segments(
                            event,
                            bundle,
                            speech_segments=speech_segments,
                            persona_result_id=persona_result_id,
                            segment_intents=tuple(
                                {
                                    "actions": list(frame.actions),
                                    "tendency": dict(frame.tendency),
                                }
                                for frame in expression_frames
                            ),
                            parallel=bool(
                                getattr(
                                    bundle.runtime_state,
                                    "independent_motion_parallel",
                                    False,
                                )
                            ),
                            tasks=result_state.tasks,
                            segments_by_index=result_state.segments,
                            shadow_tasks=self._independent_motion_tasks,
                        )
                        for index, motion_result in result_map.items():
                            segment_state = result_state.segments.get(index)
                            await self._publish_motion_lifecycle_event(
                                event,
                                request_id=f"motion:{persona_result_id}:{index}",
                                turn_id=turn_id,
                                message_id=(
                                    segment_state.segment_message_id
                                    if segment_state is not None
                                    else None
                                ),
                                payload=(
                                    motion_result.motion_payload
                                    if motion_result is not None
                                    else None
                                ),
                                reason=(
                                    motion_result.reason
                                    if motion_result is not None
                                    else "motion_result_missing"
                                ),
                            )
                        for index, segment_state in result_state.segments.items():
                            future = segment_state.result_future
                            if future is not None and not future.done():
                                future.set_result(result_map.get(index))
                        if event_context.agent_stop_requested:
                            logger.debug(
                                "WIRING independent_motion.segment_results_discarded "
                                "reason=turn_terminated turn_id=%s persona_result_id=%s",
                                turn_id,
                                persona_result_id,
                            )
                            return {}
                        return result_map
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "WIRING independent_motion.segment_generation_failed "
                            "turn_id=%s persona_result_id=%s error=%s",
                            turn_id,
                            persona_result_id,
                            exc,
                            exc_info=True,
                        )
                        return {}
                    finally:
                        for segment_state in result_state.segments.values():
                            future = segment_state.result_future
                            if future is not None and not future.done():
                                if event_context.agent_stop_requested:
                                    future.cancel()
                                else:
                                    future.set_result(None)
                        if isinstance(generation_task, asyncio.Task):
                            result_state.tasks.discard(generation_task)

                generation_task = asyncio.create_task(
                    _generate_for_persona_result(),
                    name=f"ag99live-persona-motion-{persona_result_id[:12]}",
                )
                result_state.generation_task = generation_task
                if not sessions.register_result_task(
                    PersonaTurnIdentity(turn_id),
                    persona_result_id,
                    generation_task,
                ):
                    generation_task.cancel()
                    logger.warning(
                        "WIRING independent_motion.segment_generation_skipped "
                        "reason=task_tracking_unavailable turn_id=%s",
                        turn_id,
                    )
                    return
                self._independent_motion_tasks.add(generation_task)
                generation_task.add_done_callback(
                    self._independent_motion_tasks.discard
                )
                logger.debug(
                    "WIRING independent_motion.segment_generation_started "
                    "turn_id=%s persona_result_id=%s phase=%s segment_count=%s",
                    turn_id,
                    persona_result_id,
                    phase,
                    len(speech_segments),
                )
                return

    async def terminate(self) -> None:
        capture = getattr(self, "_desktop_capture", None)
        if capture is not None:
            await capture.stop()
        presence_capture = getattr(self, "_desktop_presence_capture", None)
        if presence_capture is not None:
            await presence_capture.stop()
        tasks = list(self._independent_motion_tasks)
        self._independent_motion_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _configure_noisy_loggers() -> None:
    for logger_name in (
        "pyffmpeg",
        "pyffmpeg.FFmpeg",
        "pyffmpeg.misc.Paths",
    ):
        logging.getLogger(logger_name).setLevel(logging.CRITICAL)
