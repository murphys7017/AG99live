from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from astrbot.api import logger
from ..core_compatibility import (
    supports_interaction_contributors,
    supports_interaction_result_event_filter,
    supports_persona_segment_stream_hooks,
)
from ..live2d.cache.runtime_cache import (
    build_live2d_directory_md5,
    load_live2d_runtime_cache,
    save_live2d_runtime_cache,
)
from ..live2d.scanner.scan import scan_live2d_models
from ..live2d.semantic_axis_profile import (
    SemanticAxisProfile,
    SemanticAxisProfileError,
    collect_bindable_parameter_ids,
    ensure_semantic_axis_profile,
    save_semantic_axis_profile,
)
from ..motion.performance_curve import PerformanceCurveRuntime
from ..motion.material_catalog import build_motion_material_catalog
from ..prompts.expression_intensity import normalize_expression_intensity_settings
from ..prompts.expression_examples import resolve_expression_examples
from ..prompts.semantic_axis_prompt import profile_prompt_axes
from ..prompts.motion_selector import (
    MotionReferenceExamplesResolution,
    resolve_motion_reference_examples,
)
from ..protocol.builder import build_system_model_sync
from ..protocol.schema_versions import MODEL_INFO_SCHEMA_VERSION
from ..providers.contracts import ProviderRegistry
from .client_profile import (
    DEFAULT_CLIENT_NICKNAME,
    DEFAULT_CLIENT_UID,
    normalize_client_nickname,
    normalize_client_uid,
)
from .motion_emotion import MotionEmotionSnapshots
from .motion_lab import MotionLabRawEventStore, MotionLabRecorder
from .motion_state import MotionTuningStore
from .persona_lifecycle import PersonaTurnSessionRegistry
from .plugin_runtime import (
    DEFAULT_PRE_ACTION_PROVIDER_ID,
    DEFAULT_SPEECH_MS_PER_HAN_CHAR,
    MAX_SPEECH_MS_PER_HAN_CHAR,
    PluginConfigSnapshot,
    get_config_value,
    resolve_speech_recognition_source,
)

LIVE2D_SCAN_CACHE_VERSION = "live2d_scan_cache.v3"


class RuntimeStateConfigurationError(RuntimeError):
    """Raised when an explicitly enabled runtime capability is misconfigured."""


def _bounded_config_number(
    config: Any,
    key: str,
    *,
    default: int | float,
    minimum: int | float,
    maximum: int | float,
    integer: bool,
) -> int | float:
    raw = get_config_value(config, key, default)
    if isinstance(raw, bool):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    bounded = min(max(value, minimum), maximum)
    return int(bounded) if integer else bounded


class RuntimeState:
    def __init__(
        self,
        *,
        platform_config: Any,
        plugin_context: Any,
        provider_registry: ProviderRegistry | None = None,
        plugin_config: Any,
        plugin_config_loader: Callable[[], PluginConfigSnapshot | None] | None,
        host: str,
        http_port: int,
        platform_id: str,
        client_uid: str,
        live2ds_dir: Any,
        runtime_cache_dir: Path | None = None,
        state_dir: Path | None = None,
    ) -> None:
        self.platform_config = platform_config
        self.host = host
        self.http_port = http_port
        self.platform_id = platform_id
        self.live2ds_dir = live2ds_dir
        self.runtime_cache_dir = Path(runtime_cache_dir) if runtime_cache_dir is not None else None
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.client_uid = normalize_client_uid(client_uid, DEFAULT_CLIENT_UID)
        self.client_nickname = DEFAULT_CLIENT_NICKNAME

        self.plugin_config = self._clone_plugin_config(plugin_config)
        self.plugin_config_source = "constructor"
        self.plugin_config_path: str | None = None
        self.plugin_config_mtime_ns: int | None = None
        self.motion_emotion = MotionEmotionSnapshots(plugin_context)
        self.plugin_context = plugin_context
        self.provider_registry = provider_registry
        self.plugin_config_loader = plugin_config_loader

        self.performance_curve_provider_id = ""
        self.enable_performance_curve = False
        self.independent_motion_enabled = False
        self.independent_motion_provider_id = ""
        self.expression_intensity_settings = normalize_expression_intensity_settings()
        self.pre_action_enabled = True
        self.pre_action_provider_id = DEFAULT_PRE_ACTION_PROVIDER_ID
        self.pre_action_budget_ms = 1500
        self.independent_motion_shadow_enabled = False
        self.independent_motion_shadow_provider_id = ""
        self.independent_motion_shadow_timeout_seconds = 5.0
        self.independent_motion_stream_preview_enabled = False
        self.independent_motion_speech_ms_per_han_char = DEFAULT_SPEECH_MS_PER_HAN_CHAR
        self.independent_motion_history_turns = 6
        self.independent_motion_parallel = False
        self.independent_motion_max_concurrency = 4
        self.independent_motion_segment_timeout_seconds = 5.0
        self.persona_sessions = PersonaTurnSessionRegistry()
        self.passive_behavior_enabled = False
        self.passive_behavior_provider_id = ""
        self.passive_behavior_request_interval_ms = 500
        self.passive_behavior_cooldown_ms = 3000
        self.passive_behavior_result_ttl_ms = 2500
        self.passive_behavior_timeout_seconds = 3.0
        self.speech_recognition_source = "astrbot"
        self.astrbot_stt_provider_id = ""
        self.fast_asr_enabled = False
        self.fast_asr_endpoint = ""
        self.fast_asr_model_dir = ""
        self.fast_asr_provider = "cpu"
        self.fast_asr_num_threads = 4
        self.interaction_contributors_available = supports_interaction_contributors(
            plugin_context
        )
        self.interaction_result_event_filter_available = (
            supports_interaction_result_event_filter(plugin_context)
        )
        self.persona_segment_stream_hooks_available = (
            supports_persona_segment_stream_hooks()
        )
        self._registered_persona_effect_enabled: bool | None = None
        self.motion_tuning_fewshot_enabled = True
        self.motion_tuning_fewshot_count = 4
        self.motion_tuning_user_fewshot_count = 3
        self.runtime_cache_root_error = ""
        self.runtime_cache_segment_errors: dict[str, str] = {}
        self._motion_tuning_store = MotionTuningStore(
            storage_path=(
                self.state_dir / "motion_tuning_samples.json"
                if self.state_dir is not None
                else None
            ),
            get_selected_profile=self._get_selected_semantic_axis_profile,
            get_turn_context=self._get_motion_lab_turn_context,
        )
        self.motion_lab_recorder = self._build_motion_lab_recorder()
        self.vad_config: dict[str, Any] = {}
        self.model_info: dict[str, Any] = {}
        self.image_cooldown_seconds = 0
        self.selected_performance_curve_provider: Any | None = None
        self.selected_independent_motion_provider: Any | None = None
        self.selected_pre_action_provider: Any | None = None
        self.selected_independent_motion_shadow_provider: Any | None = None
        self.selected_passive_behavior_provider: Any | None = None
        self.performance_curve_runtime = PerformanceCurveRuntime(runtime_state=self)
        self._live2d_runtime_cache_path = (
            self.runtime_cache_dir / "live2d_runtime_cache.json"
            if self.runtime_cache_dir is not None
            else None
        )
        self._runtime_cache_payload = self._load_runtime_cache_payload()
        self._motion_tuning_store.load()
        self.last_sent_model_signature: str | None = None

    def supports_text_chat_stream(self, provider: Any) -> bool:
        if self.provider_registry is None:
            return False
        return self.provider_registry.supports_text_chat_stream(provider)

    def resolve_current_chat_provider(
        self,
        provider_id: str,
        *,
        cached_provider: Any | None = None,
        cache_attribute: str | None = None,
    ) -> Any | None:
        """Resolve a live Provider after AstrBot hot-reloads its instances."""

        normalized_id = str(provider_id or "").strip()
        registry = self.provider_registry
        getter = getattr(registry, "get_chat_provider", None)
        if not normalized_id or not callable(getter):
            return cached_provider

        current_provider = getter(normalized_id)
        if cache_attribute:
            setattr(self, cache_attribute, current_provider)
        if current_provider is not cached_provider:
            logger.debug(
                "Refreshed AG99live Provider binding after host lifecycle change "
                "(provider_id=%s, had_cached=%s, has_current=%s)",
                normalized_id,
                cached_provider is not None,
                current_provider is not None,
            )
        return current_provider

    def _build_motion_lab_recorder(self) -> MotionLabRecorder | None:
        if self.state_dir is None:
            return None
        return MotionLabRecorder(
            store=MotionLabRawEventStore(self.state_dir / "motion_lab.sqlite3"),
            batch_size=20,
        )

    def _get_motion_lab_turn_context(
        self,
        turn_id: str,
        message_id: str,
    ) -> dict[str, str] | None:
        recorder = self.motion_lab_recorder
        if recorder is None:
            return None
        return recorder.get_turn_context(
            turn_id=turn_id,
            message_id=message_id,
        )

    def refresh(self, *, reload_providers: bool = False) -> None:
        latest_plugin_config = self._load_latest_plugin_config()
        if latest_plugin_config is not None:
            self.plugin_config = latest_plugin_config.config
            self.plugin_config_source = latest_plugin_config.source
            self.plugin_config_path = latest_plugin_config.path
            self.plugin_config_mtime_ns = latest_plugin_config.mtime_ns

        previous_performance_curve_provider_id = self.performance_curve_provider_id
        previous_enable_performance_curve = self.enable_performance_curve
        previous_independent_motion_provider_id = self.independent_motion_provider_id
        previous_independent_motion_enabled = self.independent_motion_enabled
        previous_pre_action_provider_id = self.pre_action_provider_id
        previous_pre_action_enabled = self.pre_action_enabled
        previous_independent_motion_shadow_provider_id = (
            self.independent_motion_shadow_provider_id
        )
        previous_independent_motion_shadow_enabled = (
            self.independent_motion_shadow_enabled
        )
        previous_passive_behavior_provider_id = self.passive_behavior_provider_id
        previous_passive_behavior_enabled = self.passive_behavior_enabled
        general_config = get_config_value(self.plugin_config, "general", {})
        live2d_input_config = get_config_value(self.plugin_config, "live2d_input", {})
        performance_curve_config = get_config_value(
            self.plugin_config,
            "performance_curve",
            {},
        )
        independent_motion_config = get_config_value(
            self.plugin_config,
            "independent_motion",
            {},
        )
        expression_intensity_config = get_config_value(
            self.plugin_config,
            "expression_intensity",
            {},
        )
        pre_action_config = get_config_value(
            self.plugin_config,
            "pre_action",
            {},
        )
        passive_behavior_config = get_config_value(
            self.plugin_config,
            "passive_behavior",
            {},
        )
        fast_asr_config = get_config_value(self.plugin_config, "fast_asr", {})
        vad_config = get_config_value(self.plugin_config, "vad", {})
        self.client_uid = normalize_client_uid(
            get_config_value(general_config, "client_uid", self.client_uid),
            DEFAULT_CLIENT_UID,
        )
        self.client_nickname = normalize_client_nickname(
            get_config_value(
                general_config,
                "client_nickname",
                self.client_nickname,
            ),
            DEFAULT_CLIENT_NICKNAME,
        )
        self.performance_curve_provider_id = get_config_value(
            performance_curve_config,
            "provider_id",
            "",
        )
        self.enable_performance_curve = bool(
            get_config_value(performance_curve_config, "enabled", False)
        )
        self.independent_motion_enabled = bool(
            get_config_value(independent_motion_config, "enabled", False)
        )
        persona_effect_enabled = (
            self.interaction_contributors_available
            and not self.independent_motion_enabled
        )
        if self._registered_persona_effect_enabled != persona_effect_enabled:
            from ..middleware import set_ag99live_motion_persona_effect_enabled

            set_ag99live_motion_persona_effect_enabled(
                self.plugin_context,
                enabled=persona_effect_enabled,
            )
            self._registered_persona_effect_enabled = persona_effect_enabled
        self.independent_motion_provider_id = str(
            get_config_value(independent_motion_config, "provider_id", "") or ""
        ).strip()
        self.expression_intensity_settings = normalize_expression_intensity_settings(
            expression_intensity_config
        )
        self.pre_action_enabled = bool(
            get_config_value(pre_action_config, "enabled", True)
        )
        self.pre_action_provider_id = str(
            get_config_value(
                pre_action_config,
                "provider_id",
                DEFAULT_PRE_ACTION_PROVIDER_ID,
            )
            or ""
        ).strip()
        self.pre_action_budget_ms = int(
            _bounded_config_number(
                pre_action_config,
                "budget_ms",
                default=1500,
                minimum=800,
                maximum=5000,
                integer=True,
            )
        )
        self.independent_motion_shadow_enabled = bool(
            get_config_value(independent_motion_config, "shadow_enabled", False)
        )
        self.independent_motion_shadow_provider_id = str(
            get_config_value(independent_motion_config, "shadow_provider_id", "")
            or ""
        ).strip()
        self.independent_motion_shadow_timeout_seconds = _bounded_config_number(
            independent_motion_config,
            "shadow_timeout_seconds",
            default=5.0,
            minimum=0.5,
            maximum=60.0,
            integer=False,
        )
        self.independent_motion_stream_preview_enabled = bool(
            get_config_value(
                independent_motion_config,
                "stream_preview_enabled",
                False,
            )
        )
        self.passive_behavior_enabled = bool(
            get_config_value(passive_behavior_config, "enabled", False)
        )
        self.passive_behavior_provider_id = str(
            get_config_value(passive_behavior_config, "provider_id", "") or ""
        ).strip()
        self.passive_behavior_request_interval_ms = int(
            _bounded_config_number(
                passive_behavior_config,
                "request_interval_ms",
                default=500,
                minimum=250,
                maximum=60000,
                integer=True,
            )
        )
        self.passive_behavior_cooldown_ms = int(
            _bounded_config_number(
                passive_behavior_config,
                "cooldown_ms",
                default=3000,
                minimum=0,
                maximum=120000,
                integer=True,
            )
        )
        self.passive_behavior_result_ttl_ms = int(
            _bounded_config_number(
                passive_behavior_config,
                "result_ttl_ms",
                default=2500,
                minimum=250,
                maximum=30000,
                integer=True,
            )
        )
        self.passive_behavior_timeout_seconds = float(
            _bounded_config_number(
                passive_behavior_config,
                "timeout_seconds",
                default=3.0,
                minimum=0.5,
                maximum=30.0,
                integer=False,
            )
        )
        self.speech_recognition_source = resolve_speech_recognition_source(fast_asr_config)
        self.fast_asr_enabled = self.speech_recognition_source != "astrbot"
        self.astrbot_stt_provider_id = (
            str(get_config_value(fast_asr_config, "stt_provider_id", "")).strip()
            if self.speech_recognition_source == "astrbot"
            else ""
        )
        self.fast_asr_endpoint = (
            str(get_config_value(fast_asr_config, "endpoint", "")).strip()
            if self.speech_recognition_source == "server"
            else ""
        )
        self.fast_asr_model_dir = str(
            get_config_value(fast_asr_config, "model_dir", "") or ""
        ).strip()
        provider = str(get_config_value(fast_asr_config, "provider", "cpu") or "cpu").strip().lower()
        self.fast_asr_provider = provider if provider in {"cpu", "cuda"} else "cpu"
        try:
            self.fast_asr_num_threads = max(
                1,
                min(int(get_config_value(fast_asr_config, "num_threads", 4)), 16),
            )
        except (TypeError, ValueError):
            self.fast_asr_num_threads = 4
        try:
            self.independent_motion_history_turns = max(
                0,
                min(
                    int(
                        get_config_value(
                            independent_motion_config,
                            "history_turns",
                            6,
                        )
                    ),
                    20,
                ),
            )
        except (TypeError, ValueError):
            self.independent_motion_history_turns = 6
        self.independent_motion_speech_ms_per_han_char = int(
            _bounded_config_number(
                independent_motion_config,
                "speech_ms_per_han_char",
                default=DEFAULT_SPEECH_MS_PER_HAN_CHAR,
                minimum=1,
                maximum=MAX_SPEECH_MS_PER_HAN_CHAR,
                integer=True,
            )
        )
        self.independent_motion_parallel = bool(
            get_config_value(independent_motion_config, "parallel", False)
        )
        try:
            self.independent_motion_max_concurrency = max(
                1,
                min(
                    int(
                        get_config_value(
                            independent_motion_config,
                            "max_concurrency",
                            4,
                        )
                    ),
                    8,
                ),
            )
        except (TypeError, ValueError):
            self.independent_motion_max_concurrency = 4
        try:
            self.independent_motion_segment_timeout_seconds = max(
                0.0,
                min(
                    float(
                        get_config_value(
                            independent_motion_config,
                            "segment_timeout_seconds",
                            5.0,
                        )
                    ),
                    60.0,
                ),
            )
        except (TypeError, ValueError):
            self.independent_motion_segment_timeout_seconds = 5.0
        self.vad_config = {
            "orig_sr": 16000,
            "target_sr": 16000,
            "prob_threshold": float(
                get_config_value(vad_config, "prob_threshold", 0.4)
            ),
            "required_hits": int(
                get_config_value(vad_config, "required_hits", 3)
            ),
            "required_misses": int(
                get_config_value(vad_config, "required_misses", 16)
            ),
        }
        self.image_cooldown_seconds = max(
            int(get_config_value(live2d_input_config, "image_cooldown_seconds", 0)),
            0,
        )
        selected_model_name = str(
            get_config_value(live2d_input_config, "model_name", "")
        ).strip()
        base_url = f"http://{self.host}:{self.http_port}"
        live2d_dir_md5 = build_live2d_directory_md5(Path(self.live2ds_dir))
        cached_model_info = self._load_model_info_from_scan_cache(
            live2d_dir_md5=live2d_dir_md5,
            base_url=base_url,
            selected_model_name=selected_model_name,
        )
        if cached_model_info is not None:
            self.model_info = cached_model_info
            logger.info(
                "Loaded Live2D scan result from persistent cache "
                "(selected_model=%s, dir_md5=%s)",
                self.model_info.get("selected_model", ""),
                live2d_dir_md5[:12],
            )
        else:
            self.model_info = scan_live2d_models(
                live2ds_dir=self.live2ds_dir,
                base_url=base_url,
                selected_model_name=selected_model_name,
            )
        profiles_changed = self._attach_semantic_axis_profiles()
        if cached_model_info is None or profiles_changed:
            self._store_model_info_in_scan_cache(
                live2d_dir_md5=live2d_dir_md5,
                base_url=base_url,
                model_info=self.model_info,
            )
        self._refresh_motion_tuning_reference_examples_from_samples()

        logger.info(
            "Refreshed adapter runtime settings "
            "(config_source=%s, config_mtime_ns=%s, selected_model=%s, available_models=%s)",
            self.plugin_config_source,
            self.plugin_config_mtime_ns if self.plugin_config_mtime_ns is not None else "<none>",
            self.model_info.get("selected_model", ""),
            self.model_info.get("available_models", []),
        )

        provider_config_changed = (
            previous_performance_curve_provider_id != self.performance_curve_provider_id
            or previous_enable_performance_curve != self.enable_performance_curve
            or previous_independent_motion_provider_id
            != self.independent_motion_provider_id
            or previous_independent_motion_enabled != self.independent_motion_enabled
            or previous_pre_action_provider_id != self.pre_action_provider_id
            or previous_pre_action_enabled != self.pre_action_enabled
            or previous_independent_motion_shadow_provider_id
            != self.independent_motion_shadow_provider_id
            or previous_independent_motion_shadow_enabled
            != self.independent_motion_shadow_enabled
            or previous_passive_behavior_provider_id
            != self.passive_behavior_provider_id
            or previous_passive_behavior_enabled != self.passive_behavior_enabled
        )
        provider_binding_missing = (
            (
                self.enable_performance_curve
                and self.selected_performance_curve_provider is None
            )
            or (
                not self.enable_performance_curve
                and self.selected_performance_curve_provider is not None
            )
            or (
                self.independent_motion_enabled
                and self.selected_independent_motion_provider is None
            )
            or (
                not self.independent_motion_enabled
                and self.selected_independent_motion_provider is not None
            )
            or (
                self.pre_action_enabled
                and self.selected_pre_action_provider is None
            )
            or (
                not self.pre_action_enabled
                and self.selected_pre_action_provider is not None
            )
            or (
                self.independent_motion_shadow_enabled
                and self.selected_independent_motion_shadow_provider is None
            )
            or (
                not self.independent_motion_shadow_enabled
                and self.selected_independent_motion_shadow_provider is not None
            )
            or (
                self.passive_behavior_enabled
                and self.selected_passive_behavior_provider is None
            )
            or (
                not self.passive_behavior_enabled
                and self.selected_passive_behavior_provider is not None
            )
        )
        if reload_providers or provider_config_changed or provider_binding_missing:
            logger.info(
                "Reloading provider bindings "
                "(performance_curve: %s -> %s, performance_curve_enabled: %s -> %s)",
                previous_performance_curve_provider_id or "<default>",
                self.performance_curve_provider_id or "<default>",
                previous_enable_performance_curve,
                self.enable_performance_curve,
            )
            self.selected_performance_curve_provider = None
            self.selected_independent_motion_provider = None
            self.selected_pre_action_provider = None
            self.selected_independent_motion_shadow_provider = None
            self.selected_passive_behavior_provider = None
            self.load_selected_providers()

        return None

    async def refresh_async(
        self,
        *,
        reload_providers: bool = False,
    ) -> None:
        return self.refresh(reload_providers=reload_providers)

    def load_selected_providers(self) -> None:
        if self.provider_registry is None:
            logger.debug(
                "Provider registry is not attached; optional provider bindings "
                "remain unresolved until the next runtime refresh."
            )
            return

        if self.enable_performance_curve:
            if not self.performance_curve_provider_id:
                raise RuntimeStateConfigurationError(
                    "Performance curve generation is enabled but "
                    "`performance_curve_provider_id` is empty."
                )
            provider = self.provider_registry.get_chat_provider(
                self.performance_curve_provider_id
            )
            if provider is None:
                raise RuntimeStateConfigurationError(
                    "Configured performance curve provider "
                    f"`{self.performance_curve_provider_id}` was not found or is not a chat Provider."
                )
            self.selected_performance_curve_provider = provider
            logger.info(
                "Loaded performance curve provider from plugin config: %s",
                self.performance_curve_provider_id,
            )

        if self.independent_motion_enabled:
            provider = None
            if self.independent_motion_provider_id:
                provider = self.provider_registry.get_chat_provider(
                    self.independent_motion_provider_id
                )
                if provider is not None:
                    self.selected_independent_motion_provider = provider
                    logger.info(
                        "Loaded independent motion provider from plugin config: %s",
                        self.independent_motion_provider_id,
                    )
            if provider is None:
                logger.warning(
                    "Independent motion generation is enabled but provider `%s` "
                    "is not available; this turn will not use the independent motion path.",
                    self.independent_motion_provider_id or "<empty>",
                )

        if self.pre_action_enabled:
            provider = None
            if self.pre_action_provider_id:
                provider = self.provider_registry.get_chat_provider(
                    self.pre_action_provider_id
                )
                if provider is not None:
                    self.selected_pre_action_provider = provider
                    logger.info(
                        "Loaded pre-action provider from plugin config: %s",
                        self.pre_action_provider_id,
                    )
            else:
                provider = self.selected_independent_motion_provider
                if provider is not None:
                    self.selected_pre_action_provider = provider
                    logger.info(
                        "Pre-action provider is not configured; falling back to independent motion provider: %s",
                        self.independent_motion_provider_id or "<empty>",
                    )
            if provider is None:
                logger.warning(
                    "Pre-action is enabled but provider `%s` is not available; pre-action is paused.",
                    self.pre_action_provider_id
                    or self.independent_motion_provider_id
                    or "<empty>",
                )

        if self.independent_motion_shadow_enabled:
            provider = None
            if self.independent_motion_shadow_provider_id:
                provider = self.provider_registry.get_chat_provider(
                    self.independent_motion_shadow_provider_id
                )
                if (
                    provider is not None
                    and self.independent_motion_shadow_provider_id
                    != self.independent_motion_provider_id
                ):
                    self.selected_independent_motion_shadow_provider = provider
                    logger.info(
                        "Loaded independent motion shadow provider: %s",
                        self.independent_motion_shadow_provider_id,
                    )
                elif self.independent_motion_shadow_provider_id == self.independent_motion_provider_id:
                    provider = None
                    logger.warning(
                        "Independent motion shadow provider must differ from the primary provider: %s",
                        self.independent_motion_shadow_provider_id,
                    )
            if provider is None:
                logger.warning(
                    "Independent motion shadow is enabled but provider `%s` is unavailable; shadow collection is paused.",
                    self.independent_motion_shadow_provider_id or "<empty>",
                )

        if self.passive_behavior_enabled:
            provider = (
                self.provider_registry.get_chat_provider(
                    self.passive_behavior_provider_id
                )
                if self.passive_behavior_provider_id
                else None
            )
            if provider is not None:
                self.selected_passive_behavior_provider = provider
                logger.info(
                    "Loaded passive behavior streaming provider: %s",
                    self.passive_behavior_provider_id,
                )
            else:
                logger.warning(
                    "Passive behavior is enabled but streaming provider `%s` "
                    "is not available; background actions are paused.",
                    self.passive_behavior_provider_id or "<empty>",
                )

    def resolve_stt_provider(self) -> Any:
        """Resolve the current host STT provider for the desktop session."""
        if self.provider_registry is None:
            raise RuntimeStateConfigurationError(
                "Provider registry is unavailable while resolving the STT provider."
            )

        provider = self.provider_registry.get_stt_provider(
            platform_id=self.platform_id,
            client_uid=self.client_uid,
            provider_id=self.astrbot_stt_provider_id,
        )
        if provider is None:
            if self.astrbot_stt_provider_id:
                raise RuntimeStateConfigurationError(
                    f"AstrBot STT provider is unavailable: {self.astrbot_stt_provider_id}"
                )
            raise RuntimeStateConfigurationError(
                "AstrBot has no active STT provider for the AG99live desktop session."
            )
        return provider

    def build_current_model_payload(self) -> dict[str, Any]:
        runtime_cache_errors = self._build_runtime_cache_error_payload()
        model_info_payload = _project_frontend_model_info(self.model_info)
        return build_system_model_sync(
            model_info=model_info_payload,
            runtime_cache_errors=runtime_cache_errors,
        )

    def save_semantic_axis_profile_update(
        self,
        *,
        model_name: str,
        profile_payload: Any,
        expected_revision: Any,
    ) -> SemanticAxisProfile:
        model = self._get_model_payload_by_name(model_name)
        model_dir = self._resolve_model_dir(model_name)
        model["semantic_axis_profile"] = deepcopy(
            ensure_semantic_axis_profile(
                model_dir=model_dir,
                model_payload=model,
            )
        )

        saved_profile = save_semantic_axis_profile(
            model_dir=model_dir,
            model_name=model_name,
            profile_payload=profile_payload,
            expected_revision=expected_revision,
            bindable_parameter_ids=collect_bindable_parameter_ids(model),
        )
        model["semantic_axis_profile"] = deepcopy(saved_profile)
        constraints = model.get("constraints")
        motions = constraints.get("motions") if isinstance(constraints, dict) else []
        model["motion_material_catalog"] = build_motion_material_catalog(
            model_id=model_name,
            motions=motions,
            parameter_action_library=model.get("parameter_action_library"),
            semantic_axis_profile=saved_profile,
            source_hash=str(saved_profile.get("source_hash") or "").strip(),
        )
        self._persist_runtime_cache_payload()
        self._refresh_motion_tuning_reference_examples_from_samples()
        return saved_profile

    def list_motion_tuning_samples(self) -> list[dict[str, Any]]:
        return self._motion_tuning_store.list_samples()

    def get_motion_tuning_samples_load_error(self) -> str:
        return self._motion_tuning_store.samples_load_error

    def get_motion_tuning_store_root_error(self) -> str:
        return "" if self.state_dir is not None else "motion_tuning_store_path_unavailable"

    def get_runtime_cache_root_error(self) -> str:
        return self.runtime_cache_root_error

    def list_runtime_cache_segment_errors(self) -> dict[str, str]:
        return dict(self.runtime_cache_segment_errors)

    def list_motion_tuning_fewshot_diagnostics(self) -> list[str]:
        resolution = self._resolve_motion_reference_examples()
        return [
            *self._motion_tuning_store.list_fewshot_diagnostics(),
            *resolution["diagnostics"],
        ]

    def list_effective_motion_tuning_examples(self) -> list[dict[str, Any]]:
        return self._resolve_motion_reference_examples()["examples"]

    def list_motion_tuning_reference_examples(self) -> list[dict[str, Any]]:
        return self._motion_tuning_store.list_reference_examples()

    def save_motion_tuning_sample(self, sample_payload: Any) -> dict[str, Any]:
        return self._motion_tuning_store.save_sample(sample_payload)

    def delete_motion_tuning_sample(self, sample_id: Any) -> bool:
        return self._motion_tuning_store.delete_sample(sample_id)

    def _refresh_motion_tuning_reference_examples_from_samples(self) -> None:
        self._motion_tuning_store.refresh_reference_examples()

    def _resolve_motion_reference_examples(
        self,
        request_text: str = "",
    ) -> MotionReferenceExamplesResolution:
        if self.independent_motion_enabled:
            profile = self._get_selected_semantic_axis_profile()
            if not profile:
                return {"examples": [], "diagnostics": []}
            try:
                axes = {axis["id"]: axis for axis in profile_prompt_axes(profile)}
            except ValueError as exc:
                return {"examples": [], "diagnostics": [str(exc)]}
            return resolve_expression_examples(self, axes, request_text)
        return resolve_motion_reference_examples(
            runtime_state=self,
            request_text=request_text,
        )

    def should_send_model_payload(self, signature: str, *, force: bool = False) -> bool:
        if force:
            return True
        return signature != self.last_sent_model_signature

    def build_model_payload_signature(self, payload: dict[str, Any]) -> str:
        encoded = json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def mark_model_payload_sent(self, signature: str) -> None:
        self.last_sent_model_signature = signature

    def _load_runtime_cache_payload(self) -> dict[str, Any]:
        if self._live2d_runtime_cache_path is None:
            return {"scan_cache": {}}
        payload, load_errors = load_live2d_runtime_cache(self._live2d_runtime_cache_path)
        self.runtime_cache_root_error = str(load_errors.get("root") or "").strip()
        self.runtime_cache_segment_errors = {
            key: str(value).strip()
            for key, value in load_errors.items()
            if key != "root" and str(value).strip()
        }
        return payload

    def _load_model_info_from_scan_cache(
        self,
        *,
        live2d_dir_md5: str,
        base_url: str,
        selected_model_name: str,
    ) -> dict[str, Any] | None:
        scan_cache = self._runtime_cache_payload.get("scan_cache")
        if not isinstance(scan_cache, dict):
            return None

        cache_version = str(scan_cache.get("cache_version") or "").strip()
        if cache_version != LIVE2D_SCAN_CACHE_VERSION:
            self._clear_persistent_caches(reset_scan_cache=True)
            return None

        cached_md5 = str(scan_cache.get("live2d_dir_md5") or "").strip()
        cached_base_url = str(scan_cache.get("base_url") or "").strip()
        if not cached_md5 or cached_md5 != live2d_dir_md5:
            self._clear_persistent_caches(reset_scan_cache=True)
            return None
        if cached_base_url != base_url:
            return None

        model_info = scan_cache.get("model_info")
        if not isinstance(model_info, dict):
            return None
        if (
            str(model_info.get("schema_version") or "").strip()
            != MODEL_INFO_SCHEMA_VERSION
        ):
            self._clear_persistent_caches(reset_scan_cache=True)
            return None

        result = deepcopy(model_info)
        models = [
            model
            for model in result.get("models", [])
            if isinstance(model, dict) and str(model.get("name") or "").strip()
        ]
        if not models:
            return None if selected_model_name else result

        available_models = [
            str(model.get("name") or "").strip()
            for model in models
            if str(model.get("name") or "").strip()
        ]
        if selected_model_name and selected_model_name not in available_models:
            return None
        selected_model = selected_model_name or available_models[0]
        result["selected_model"] = selected_model
        result["available_models"] = available_models
        return result

    def _store_model_info_in_scan_cache(
        self,
        *,
        live2d_dir_md5: str,
        base_url: str,
        model_info: dict[str, Any],
    ) -> None:
        self._runtime_cache_payload["scan_cache"] = {
            "cache_version": LIVE2D_SCAN_CACHE_VERSION,
            "live2d_dir_md5": live2d_dir_md5,
            "base_url": base_url,
            "model_info": deepcopy(model_info),
        }
        self._persist_runtime_cache_payload()

    def _clear_persistent_caches(self, *, reset_scan_cache: bool) -> None:
        if reset_scan_cache:
            self._runtime_cache_payload["scan_cache"] = {}
        self._persist_runtime_cache_payload()

    def _attach_semantic_axis_profiles(self) -> bool:
        models = self.model_info.get("models", [])
        if not isinstance(models, list):
            return False
        changed = False
        for model in models:
            if not isinstance(model, dict):
                continue
            model_name = str(model.get("name") or "").strip()
            if not model_name:
                continue
            previous_profile = model.get("semantic_axis_profile")
            previous_catalog = model.get("motion_material_catalog")
            profile = ensure_semantic_axis_profile(
                model_dir=self._resolve_model_dir(model_name),
                model_payload=model,
            )
            model["semantic_axis_profile"] = deepcopy(profile)
            constraints = model.get("constraints")
            motions = constraints.get("motions") if isinstance(constraints, dict) else []
            model["motion_material_catalog"] = build_motion_material_catalog(
                model_id=model_name,
                motions=motions,
                parameter_action_library=model.get("parameter_action_library"),
                semantic_axis_profile=profile,
                source_hash=str(profile.get("source_hash") or "").strip(),
            )
            if not _same_material_catalog_identity(
                previous_profile,
                profile,
                previous_catalog,
                model["motion_material_catalog"],
            ):
                changed = True
        return changed

    def _get_model_payload_by_name(self, model_name: str) -> dict[str, Any]:
        normalized_name = str(model_name or "").strip()
        if not normalized_name:
            raise SemanticAxisProfileError("`model_name` is required.")
        for model in self.model_info.get("models", []):
            if not isinstance(model, dict):
                continue
            if str(model.get("name") or "").strip() == normalized_name:
                return model
        raise SemanticAxisProfileError(f"Unknown Live2D model: `{normalized_name}`.")

    def _resolve_model_dir(self, model_name: str) -> Path:
        normalized_name = str(model_name or "").strip()
        if not normalized_name:
            raise SemanticAxisProfileError("`model_name` is required.")
        return Path(self.live2ds_dir) / normalized_name

    def _get_selected_semantic_axis_profile(self) -> dict[str, Any] | None:
        selected_model_name = str(self.model_info.get("selected_model") or "").strip()
        if not selected_model_name:
            return None
        for model in self.model_info.get("models", []):
            if not isinstance(model, dict):
                continue
            if str(model.get("name") or "").strip() != selected_model_name:
                continue
            profile = model.get("semantic_axis_profile")
            if isinstance(profile, dict):
                return profile
        return None

    def _persist_runtime_cache_payload(self) -> None:
        if self.runtime_cache_root_error:
            logger.warning(
                "Skip persisting runtime cache while root cache error is active: %s",
                self.runtime_cache_root_error,
            )
            return
        if self.runtime_cache_segment_errors:
            logger.warning(
                "Skip persisting runtime cache while segment cache errors are active: %s",
                self.runtime_cache_segment_errors,
            )
            return
        if self._live2d_runtime_cache_path is None:
            return
        save_live2d_runtime_cache(self._live2d_runtime_cache_path, self._runtime_cache_payload)

    def _build_runtime_cache_error_payload(self) -> dict[str, str]:
        payload = {
            key: value
            for key, value in self.runtime_cache_segment_errors.items()
            if str(key).strip() and str(value).strip()
        }
        if self.runtime_cache_root_error:
            payload["root"] = self.runtime_cache_root_error
        return payload

    @staticmethod
    def _clone_plugin_config(config: Any) -> Any:
        if config is None:
            return {}
        return deepcopy(config)

    def _load_latest_plugin_config(self) -> PluginConfigSnapshot | None:
        if self.plugin_config_loader is None:
            return PluginConfigSnapshot(
                config=self._clone_plugin_config(self.plugin_config),
                source=self.plugin_config_source,
                path=self.plugin_config_path,
                mtime_ns=self.plugin_config_mtime_ns,
            )

        try:
            latest_config = self.plugin_config_loader()
        except Exception as exc:
            logger.error("Failed to reload plugin config from plugin runtime: %s", exc)
            raise RuntimeError(f"Failed to reload plugin config from plugin runtime: {exc}") from exc

        if latest_config is None:
            return None

        if not isinstance(latest_config, PluginConfigSnapshot):
            logger.error(
                "Invalid plugin config snapshot from plugin runtime: expected PluginConfigSnapshot, got `%s`.",
                type(latest_config).__name__,
            )
            raise RuntimeError(
                "Invalid plugin config snapshot from plugin runtime: expected PluginConfigSnapshot."
            )
        if not isinstance(latest_config.config, dict):
            logger.error(
                "Invalid plugin config snapshot from plugin runtime: expected a JSON object, got `%s`.",
                type(latest_config.config).__name__,
            )
            raise RuntimeError(
                "Invalid plugin config snapshot from plugin runtime: expected a JSON object."
            )

        return PluginConfigSnapshot(
            config=self._clone_plugin_config(latest_config.config),
            source=latest_config.source,
            path=latest_config.path,
            mtime_ns=latest_config.mtime_ns,
        )


def _same_material_catalog_identity(
    previous_profile: Any,
    current_profile: Any,
    previous_catalog: Any,
    current_catalog: Any,
) -> bool:
    if not isinstance(previous_profile, dict) or not isinstance(current_profile, dict):
        return False
    profile_keys = ("profile_id", "revision", "source_hash")
    if any(previous_profile.get(key) != current_profile.get(key) for key in profile_keys):
        return False
    if not isinstance(previous_catalog, dict) or not isinstance(current_catalog, dict):
        return False
    catalog_keys = (
        "schema_version",
        "model_id",
        "profile_id",
        "profile_revision",
        "source_hash",
    )
    if not all(previous_catalog.get(key) == current_catalog.get(key) for key in catalog_keys):
        return False
    previous_summary = previous_catalog.get("summary")
    current_summary = current_catalog.get("summary")
    if not isinstance(previous_summary, dict) or not isinstance(current_summary, dict):
        return False
    summary_keys = (
        "fragment_count",
        "atom_count",
        "ambient_fragment_count",
        "ambient_atom_count",
        "compatible_fragment_count",
        "compatible_atom_count",
        "status_counts",
        "reason_counts",
    )
    return all(
        previous_summary.get(key) == current_summary.get(key)
        for key in summary_keys
    )


def _project_frontend_model_info(model_info: dict[str, Any]) -> dict[str, Any]:
    root_fields = (
        "schema_version",
        "selected_model",
        "available_models",
    )
    missing_root_fields = [field for field in root_fields if field not in model_info]
    if missing_root_fields:
        raise RuntimeError(
            "live2d_frontend_model_info_projection_missing_fields:"
            + ",".join(missing_root_fields)
        )
    schema_version = str(model_info["schema_version"] or "").strip()
    if schema_version != MODEL_INFO_SCHEMA_VERSION:
        raise RuntimeError(
            "live2d_frontend_model_info_schema_mismatch:"
            f"{schema_version or '<empty>'}:{MODEL_INFO_SCHEMA_VERSION}"
        )
    model_fields = (
        "name",
        "root_path",
        "model_path",
        "model_url",
        "icon_url",
        "parameter_scan",
        "parameter_action_library",
        "constraints",
        "semantic_axis_profile",
        "voice_following_profile",
    )
    models = model_info.get("models")
    if not isinstance(models, list):
        raise RuntimeError("live2d_model_info_models_invalid")
    projected_models: list[dict[str, Any]] = []
    for model in models:
        if not isinstance(model, dict):
            raise RuntimeError("live2d_model_info_model_invalid")
        missing = [field for field in model_fields if field not in model]
        if missing:
            raise RuntimeError(
                "live2d_frontend_model_projection_missing_fields:"
                + ",".join(missing)
            )
        projected_model = {field: deepcopy(model[field]) for field in model_fields}
        if "motion_material_catalog" in model:
            projected_model["motion_material_catalog"] = _project_frontend_motion_material_catalog(
                model["motion_material_catalog"]
            )
        projected_model["constraints"] = _project_frontend_resource_constraints(
            model["constraints"]
        )
        projected_models.append(projected_model)
    return {
        **{field: deepcopy(model_info[field]) for field in root_fields},
        "models": projected_models,
    }


def _project_frontend_resource_constraints(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuntimeError("live2d_model_constraints_invalid")
    expressions = value.get("expressions")
    motions = value.get("motions")
    if not isinstance(expressions, list) or not isinstance(motions, list):
        raise RuntimeError("live2d_model_resource_constraints_invalid")
    if not all(isinstance(item, dict) for item in expressions):
        raise RuntimeError("live2d_expression_resource_constraint_invalid")
    if not all(isinstance(item, dict) for item in motions):
        raise RuntimeError("live2d_motion_resource_constraint_invalid")
    expression_fields = (
        "name",
        "file",
        "catalog_id",
        "catalog_expose_as_resource",
        "parameter_ids",
    )
    motion_fields = (
        "name",
        "file",
        "catalog_id",
        "catalog_expose_as_resource",
        "group",
        "group_index",
        "duration",
        "parameter_ids",
        "catalog_label",
        "catalog_intensity",
    )
    for resource_type, items, fields in (
        ("expression", expressions, expression_fields),
        ("motion", motions, motion_fields),
    ):
        for index, item in enumerate(items):
            missing = [field for field in fields if field not in item]
            if missing:
                raise RuntimeError(
                    f"live2d_{resource_type}_resource_projection_missing_fields:"
                    f"{index}:" + ",".join(missing)
                )
    return {
        "expressions": [
            {field: deepcopy(item[field]) for field in expression_fields}
            for item in expressions
        ],
        "motions": [
            {field: deepcopy(item[field]) for field in motion_fields}
            for item in motions
        ],
    }


def _project_frontend_motion_material_catalog(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuntimeError("live2d_motion_material_catalog_invalid")

    root_fields = (
        "schema_version",
        "model_id",
        "profile_id",
        "profile_revision",
        "source_hash",
        "summary",
        "fragments",
        "atoms",
        "diagnostics",
    )
    missing_root_fields = [field for field in root_fields if field not in value]
    if missing_root_fields:
        raise RuntimeError(
            "live2d_motion_material_catalog_missing_fields:"
            + ",".join(missing_root_fields)
        )

    summary = value["summary"]
    if not isinstance(summary, dict):
        raise RuntimeError("live2d_motion_material_catalog_summary_invalid")
    summary_fields = (
        "fragment_count",
        "atom_count",
        "ambient_fragment_count",
        "ambient_atom_count",
        "compatible_fragment_count",
        "compatible_atom_count",
        "status_counts",
        "reason_counts",
    )
    missing_summary_fields = [field for field in summary_fields if field not in summary]
    if missing_summary_fields:
        raise RuntimeError(
            "live2d_motion_material_catalog_summary_missing_fields:"
            + ",".join(missing_summary_fields)
        )

    diagnostics = value["diagnostics"]
    if not isinstance(diagnostics, dict):
        raise RuntimeError("live2d_motion_material_catalog_diagnostics_invalid")
    diagnostics_fields = ("profile_ready", "status_counts", "reason_counts")
    missing_diagnostic_fields = [
        field for field in diagnostics_fields if field not in diagnostics
    ]
    if missing_diagnostic_fields:
        raise RuntimeError(
            "live2d_motion_material_catalog_diagnostics_missing_fields:"
            + ",".join(missing_diagnostic_fields)
        )

    compact_fragments: list[dict[str, Any]] = []
    fragment_fields = (
        "id",
        "source_motion",
        "source_file",
        "duration_ms",
        "channels",
        "domains",
        "parameter_ids",
        "axis_ids",
        "component_ids",
        "intensity",
        "trait",
        "tags",
        "recommended_scenarios",
        "compatibility_groups",
        "status",
        "status_reasons",
    )
    fragments = value["fragments"]
    if not isinstance(fragments, list):
        raise RuntimeError("live2d_motion_material_catalog_fragments_invalid")
    for index, item in enumerate(fragments):
        if not isinstance(item, dict):
            raise RuntimeError(f"live2d_motion_material_fragment_invalid:{index}")
        missing = [field for field in fragment_fields if field not in item]
        if missing:
            raise RuntimeError(
                f"live2d_motion_material_fragment_missing_fields:{index}:"
                + ",".join(missing)
            )
        compact_fragments.append({field: deepcopy(item[field]) for field in fragment_fields})

    compact_atoms: list[dict[str, Any]] = []
    atom_fields = (
        "id",
        "parameter_id",
        "axis_ids",
        "primary_channel",
        "polarity",
        "semantic_polarity",
        "trait",
        "strength",
        "score",
        "duration_ms",
        "active_window",
        "source_fragment_id",
        "compatibility_groups",
        "status",
        "status_reasons",
    )
    atoms = value["atoms"]
    if not isinstance(atoms, list):
        raise RuntimeError("live2d_motion_material_catalog_atoms_invalid")
    for index, item in enumerate(atoms):
        if not isinstance(item, dict):
            raise RuntimeError(f"live2d_motion_material_atom_invalid:{index}")
        missing = [field for field in atom_fields if field not in item]
        if missing:
            raise RuntimeError(
                f"live2d_motion_material_atom_missing_fields:{index}:"
                + ",".join(missing)
            )
        compact_atoms.append({field: deepcopy(item[field]) for field in atom_fields})

    return {
        "schema_version": str(value["schema_version"] or "").strip(),
        "model_id": str(value["model_id"] or "").strip(),
        "profile_id": str(value["profile_id"] or "").strip(),
        "profile_revision": int(value["profile_revision"] or 0),
        "source_hash": str(value["source_hash"] or "").strip(),
        "summary": {field: deepcopy(summary[field]) for field in summary_fields},
        "fragments": compact_fragments,
        "atoms": compact_atoms,
        "diagnostics": {
            field: deepcopy(diagnostics[field]) for field in diagnostics_fields
        },
    }
