from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
import json
import os
import threading
from typing import Any

from astrbot.api import logger

_state_lock = threading.RLock()
_plugin_context: Any = None
_plugin_config: dict[str, Any] = {}
_plugin_config_object: Any = None
_plugin_config_path: str | None = None
_default_plugin_config_paths: tuple[str, ...] = ()
_control_platforms: dict[str, Any] = {}
ADAPTER_PLATFORM_NAME = "olv_pet_adapter"
ADAPTER_DISPLAY_NAME = "AG99live 桌宠适配器"
PLUGIN_CONFIG_BASENAME = "astrbot_plugin_ag99live_adapter_config.json"
# Keep the pre-action model lightweight by default. The control page still
# exposes this as an override, and an empty value uses the shared independent
# motion provider.
DEFAULT_PRE_ACTION_PROVIDER_ID = "ollama/qwen3:1.7b"
DEFAULT_SPEECH_MS_PER_HAN_CHAR = 213
MAX_SPEECH_MS_PER_HAN_CHAR = 2000
DESKTOP_SETTINGS_CONFIG_KEY = "desktop_runtime_settings"
ADAPTER_FEATURE_CONFIG_KEY = "adapter_feature_runtime"
_RETIRED_PLUGIN_CONFIG_PATHS = {
    "performance_curve": ("enabled", "provider_id"),
    "independent_motion": (
        "per_speech_segment",
        "segment_stream_enabled",
        "shadow_enabled",
        "shadow_provider_id",
        "shadow_timeout_seconds",
    ),
    "desktop_return": (
        "enabled",
        "idle_after_seconds",
        "minimum_away_seconds",
        "confirmation_seconds",
        "cooldown_seconds",
    ),
    "desktop_observation": ("provider_id", "timeout_seconds"),
    "remote_operator": (
        "default_computer",
        "computer_entries",
        "default_profile",
        "probe_max_failures",
        "profiles",
    ),
}
_RETIRED_PLUGIN_CONFIG_KEYS = (
    "live2d_model_name",
    "image_cooldown_seconds",
    "stt_provider_id",
    "enable_performance_curve",
    "performance_curve_provider_id",
    "vad_model",
    "vad_prob_threshold",
    "vad_db_threshold",
    "vad_required_hits",
    "vad_required_misses",
    "vad_smoothing_window",
    "persona_id",
    "motion_analysis_provider_id",
    "enable_action_llm_filter",
    "action_llm_filter_timeout_seconds",
    "action_llm_filter_min_selected_channels",
    "action_llm_filter_max_atoms_per_channel",
    "action_llm_filter_chunk_max_channels",
    "action_llm_filter_chunk_max_candidates",
    "motion_prompt_instruction",
    "enable_realtime_motion_plan",
    "realtime_motion_mode",
    "realtime_motion_timeout_seconds",
    "realtime_motion_fewshot_enabled",
    "realtime_motion_fewshot_count",
    "realtime_motion_user_fewshot_count",
    "realtime_motion_fixed_fewshot_with_reference_templates",
    "realtime_motion_platform_context_enabled",
    "realtime_motion_platform_description",
    "motion_generation_mode",
    "enable_inline_motion_contract",
    "remote_operator_default_computer",
    "remote_operator_computer_entries",
    "remote_operator_default_profile",
    "remote_operator_probe_max_failures",
    "remote_operator_profiles",
)
@dataclass(frozen=True)
class PluginConfigSnapshot:
    config: dict[str, Any]
    source: str
    path: str | None
    mtime_ns: int | None


def get_config_value(config: Mapping[str, Any] | None, key: str, default: Any) -> Any:
    if config is None:
        return default
    value = config.get(key, default)
    return default if value is None else value


def resolve_speech_recognition_source(config: Mapping[str, Any] | None) -> str:
    """Use the saved source, or infer it from an existing ASR configuration."""
    source = get_config_value(config, "source", "")
    if source in ("astrbot", "local", "server"):
        return source
    if not get_config_value(config, "enabled", False):
        return "astrbot"
    endpoint = str(get_config_value(config, "endpoint", "")).strip()
    return "server" if endpoint else "local"


def prune_retired_plugin_config_fields(config: dict[str, Any]) -> list[str]:
    """Remove known Adapter config keys superseded by the current nested schema."""
    removed: list[str] = []
    for key in _RETIRED_PLUGIN_CONFIG_KEYS:
        if key in config:
            del config[key]
            removed.append(key)
    for section, keys in _RETIRED_PLUGIN_CONFIG_PATHS.items():
        values = config.get(section)
        if not isinstance(values, dict):
            continue
        for key in keys:
            if key in values:
                del values[key]
                removed.append(f"{section}.{key}")
        if not values and section in config:
            del config[section]
            removed.append(section)
    return removed


def set_plugin_context(context: Any) -> None:
    global _plugin_context
    with _state_lock:
        _plugin_context = context


def get_plugin_context() -> Any:
    with _state_lock:
        return _plugin_context


def register_control_platform(platform_id: str, platform: Any) -> None:
    key = str(platform_id or "").strip()
    if not key:
        raise ValueError("control_platform_id_required")
    with _state_lock:
        _control_platforms[key] = platform


def unregister_control_platform(platform_id: str, platform: Any) -> None:
    key = str(platform_id or "").strip()
    with _state_lock:
        if _control_platforms.get(key) is platform:
            del _control_platforms[key]


def get_control_platform(platform_id: str) -> Any | None:
    key = str(platform_id or "").strip()
    with _state_lock:
        return _control_platforms.get(key)


def list_control_platforms() -> list[Any]:
    with _state_lock:
        return list(_control_platforms.values())


def reconcile_control_platforms(context: Any) -> list[Any]:
    """Re-bind the control registry to the platform instances AstrBot actually runs.

    A plugin reload drops every registration the plugin made, because the Star is
    rebuilt from scratch. Platform instances, however, belong to PlatformManager
    and survive a plugin reload: they keep their WebSocket and keep serving the
    desktop. That left the registry empty while a live adapter was still running,
    so the control page reported "no adapter instance" after every deploy.

    Rebinding from the manager makes the registry a cache of reality instead of a
    record of plugin lifetime. The stable platform metadata name identifies the
    surviving instance even when AstrBot retains an object from the previous
    plugin class after reload.
    """
    manager = getattr(context, "platform_manager", None)
    instances = getattr(manager, "platform_insts", None)
    if instances is None:
        # Nothing to verify against; leave the registry as it is.
        return list_control_platforms()

    live: dict[str, Any] = {}
    for platform in list(instances):
        metadata_method = getattr(platform, "meta", None)
        if not callable(metadata_method):
            continue
        try:
            metadata = metadata_method()
        except Exception as exc:
            logger.debug(
                "Skipping platform with unreadable metadata during AG99live "
                "control registry reconciliation (%s): %s",
                type(platform).__name__,
                exc,
            )
            continue
        if getattr(metadata, "name", None) != ADAPTER_PLATFORM_NAME:
            continue
        platform_id = str(getattr(platform, "platform_id", "") or "").strip()
        if platform_id:
            live[platform_id] = platform

    with _state_lock:
        for key, platform in live.items():
            _control_platforms[key] = platform
        for key in [known for known in _control_platforms if known not in live]:
            del _control_platforms[key]
        return list(_control_platforms.values())


def get_live_control_platform(context: Any, platform_id: str) -> Any | None:
    """Resolve a platform by id, refreshing the registry from the manager first."""
    reconcile_control_platforms(context)
    return get_control_platform(platform_id)


def set_plugin_config(
    config: Mapping[str, Any] | None,
    *,
    default_config_dir: str | os.PathLike[str] | None = None,
) -> None:
    global _plugin_config
    global _plugin_config_object
    global _plugin_config_path
    global _default_plugin_config_paths
    with _state_lock:
        # AstrBotConfig is a dict subclass with framework-owned state that is not deepcopy-safe.
        _plugin_config = dict(config or {})
        _plugin_config_object = config
        config_path = getattr(config, "config_path", None)
        _plugin_config_path = config_path if isinstance(config_path, str) and config_path else None
        _default_plugin_config_paths = (
            (os.path.join(os.fspath(default_config_dir), PLUGIN_CONFIG_BASENAME),)
            if default_config_dir is not None
            else ()
        )


def _write_plugin_config_locked(config: Mapping[str, Any]) -> None:
    """Write one complete plugin snapshot while holding ``_state_lock``."""
    global _plugin_config, _plugin_config_object

    normalized = deepcopy(dict(config))
    save_config = getattr(_plugin_config_object, "save_config", None)
    if callable(save_config):
        previous = dict(_plugin_config_object)
        _plugin_config_object.clear()
        _plugin_config_object.update(normalized)
        try:
            save_config()
        except Exception:
            _plugin_config_object.clear()
            _plugin_config_object.update(previous)
            raise
        _plugin_config = normalized
        return

    path = _plugin_config_path or next(iter(_default_plugin_config_paths), None)
    if path is None:
        raise RuntimeError("plugin_config_path_unavailable")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary_path = f"{path}.tmp"
    with open(temporary_path, "w", encoding="utf-8") as handle:
        json.dump(normalized, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary_path, path)
    _plugin_config = normalized


def apply_plugin_config_patch(
    patch: Mapping[str, Mapping[str, Any]],
    *,
    validate: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Atomically merge and persist a section patch.

    The returned pair is ``(previous, current)``. Callers can use the current
    snapshot for a conditional rollback without overwriting a newer desktop
    setting update that arrived while runtime refresh was in progress.
    """
    with _state_lock:
        previous = deepcopy(get_plugin_config_snapshot().config)
        merged = deepcopy(previous)
        for section, fields in patch.items():
            current = merged.get(section)
            if not isinstance(current, dict):
                current = {}
            merged[section] = {
                **current,
                **deepcopy(dict(fields)),
            }
        if validate is not None:
            validate(merged)
        _write_plugin_config_locked(merged)
        return previous, deepcopy(merged)


def restore_plugin_config_if_current(
    *,
    expected: Mapping[str, Any],
    replacement: Mapping[str, Any],
) -> bool:
    """Restore a snapshot only when no newer writer changed the config."""
    with _state_lock:
        current = get_plugin_config_snapshot().config
        if current != dict(expected):
            return False
        _write_plugin_config_locked(replacement)
        return True


def get_plugin_config_snapshot() -> PluginConfigSnapshot:
    with _state_lock:
        disk_snapshot = _load_plugin_config_from_disk(
            _plugin_config_path,
            source_label="plugin config",
            source="plugin_config_file",
        )
        if disk_snapshot is None:
            for default_config_path in _default_plugin_config_paths:
                disk_snapshot = _load_plugin_config_from_disk(
                    default_config_path,
                    source_label="default plugin config",
                    source="default_plugin_config_file",
                )
                if disk_snapshot is not None:
                    break
        if disk_snapshot is not None:
            return disk_snapshot
        return PluginConfigSnapshot(
            config=deepcopy(_plugin_config),
            source="injected_snapshot",
            path=None,
            mtime_ns=None,
        )


def get_platform_feature_settings(
    platform_id: str,
    feature_id: str,
) -> dict[str, Any]:
    platform_key = str(platform_id or "").strip()
    feature_key = str(feature_id or "").strip()
    if not platform_key or not feature_key:
        return {}
    config = get_plugin_config_snapshot().config
    feature_root = config.get(ADAPTER_FEATURE_CONFIG_KEY)
    if not isinstance(feature_root, Mapping):
        return {}
    platform_settings = feature_root.get(platform_key)
    if not isinstance(platform_settings, Mapping):
        return {}
    feature_settings = platform_settings.get(feature_key)
    return deepcopy(dict(feature_settings)) if isinstance(feature_settings, Mapping) else {}


def get_effective_platform_feature_settings(
    platform_id: str,
    feature_id: str,
    *,
    fallback_section: str | None = None,
) -> dict[str, Any]:
    """Return global feature defaults overlaid by one platform's overrides.

    Feature policy may vary per Adapter platform, while credentials and shared
    external-service settings remain in the plugin-level section. Callers must
    pass the explicit fallback section instead of relying on feature IDs being
    identical to configuration keys.
    """
    config = get_plugin_config_snapshot().config
    base_key = str(fallback_section or feature_id or "").strip()
    base = config.get(base_key) if base_key else None
    result = deepcopy(dict(base)) if isinstance(base, Mapping) else {}
    result.update(get_platform_feature_settings(platform_id, feature_id))
    return result


def persist_platform_feature_settings(
    platform_id: str,
    feature_id: str,
    settings: Mapping[str, Any],
) -> None:
    platform_key = str(platform_id or "").strip()
    feature_key = str(feature_id or "").strip()
    if not platform_key or not feature_key:
        raise ValueError("feature_settings_identity_required")

    with _state_lock:
        config = deepcopy(get_plugin_config_snapshot().config)
        feature_root = config.get(ADAPTER_FEATURE_CONFIG_KEY)
        if not isinstance(feature_root, dict):
            feature_root = {}
            config[ADAPTER_FEATURE_CONFIG_KEY] = feature_root
        platform_settings = feature_root.get(platform_key)
        if not isinstance(platform_settings, dict):
            platform_settings = {}
            feature_root[platform_key] = platform_settings
        platform_settings[feature_key] = deepcopy(dict(settings))
        _write_plugin_config_locked(config)


def persist_platform_feature_settings_batch(
    platform_id: str,
    settings_by_feature: Mapping[str, Mapping[str, Any]],
) -> None:
    """Persist several platform feature overlays in one config write."""
    platform_key = str(platform_id or "").strip()
    if not platform_key or not isinstance(settings_by_feature, Mapping):
        raise ValueError("feature_settings_identity_required")

    normalized: dict[str, dict[str, Any]] = {}
    for feature_id, settings in settings_by_feature.items():
        feature_key = str(feature_id or "").strip()
        if not feature_key or not isinstance(settings, Mapping):
            raise ValueError("feature_settings_invalid")
        normalized[feature_key] = deepcopy(dict(settings))

    with _state_lock:
        config = deepcopy(get_plugin_config_snapshot().config)
        feature_root = config.get(ADAPTER_FEATURE_CONFIG_KEY)
        if not isinstance(feature_root, dict):
            feature_root = {}
            config[ADAPTER_FEATURE_CONFIG_KEY] = feature_root
        platform_settings = feature_root.get(platform_key)
        if not isinstance(platform_settings, dict):
            platform_settings = {}
            feature_root[platform_key] = platform_settings
        for feature_key, settings in normalized.items():
            platform_settings[feature_key] = settings
        _write_plugin_config_locked(config)


def get_persisted_desktop_settings(platform_id: str) -> dict[str, dict[str, Any]]:
    """Return the canonical desktop settings for one Adapter platform instance."""
    key = str(platform_id or "").strip()
    if not key:
        return {}
    config = get_plugin_config_snapshot().config
    root = config.get(DESKTOP_SETTINGS_CONFIG_KEY)
    if not isinstance(root, dict):
        return {}
    values = root.get(key)
    if not isinstance(values, dict):
        return {}
    return {
        str(setting_key): dict(entry)
        for setting_key, entry in values.items()
        if isinstance(setting_key, str) and isinstance(entry, dict)
    }


def persist_desktop_settings(
    platform_id: str,
    entries: Mapping[str, Mapping[str, Any]],
    *,
    missing_only: bool = False,
) -> None:
    """Merge desktop values into the latest config with at most one write."""
    platform_key = str(platform_id or "").strip()
    if not platform_key or not entries:
        return

    with _state_lock:
        config = deepcopy(get_plugin_config_snapshot().config)
        root = config.setdefault(DESKTOP_SETTINGS_CONFIG_KEY, {})
        if not isinstance(root, dict):
            root = {}
            config[DESKTOP_SETTINGS_CONFIG_KEY] = root
        values = root.setdefault(platform_key, {})
        if not isinstance(values, dict):
            values = {}
            root[platform_key] = values
        changed = False
        for key, entry in entries.items():
            current = values.get(key)
            if isinstance(current, dict) and "value" in current:
                if missing_only or current["value"] == entry["value"]:
                    continue
            values[key] = deepcopy(dict(entry))
            changed = True
        if changed:
            _write_plugin_config_locked(config)


def _load_plugin_config_from_disk(
    config_path: str | None,
    *,
    source_label: str,
    source: str,
) -> PluginConfigSnapshot | None:
    if not config_path or not os.path.exists(config_path):
        return None

    try:
        with open(config_path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as exc:
        logger.error("Failed to load %s from `%s`: %s", source_label, config_path, exc)
        raise RuntimeError(
            f"Failed to load {source_label} from `{config_path}`: {exc}"
        ) from exc

    if not isinstance(data, dict):
        logger.error(
            "Invalid %s in `%s`: expected a JSON object, got `%s`.",
            source_label,
            config_path,
            type(data).__name__,
        )
        raise RuntimeError(
            f"Invalid {source_label} in `{config_path}`: expected a JSON object."
        )
    try:
        mtime_ns = os.stat(config_path).st_mtime_ns
    except OSError:
        mtime_ns = None

    return PluginConfigSnapshot(
        config=deepcopy(data),
        source=source,
        path=config_path,
        mtime_ns=mtime_ns,
    )
