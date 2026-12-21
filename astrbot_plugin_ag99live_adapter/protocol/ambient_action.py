from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .constants import SOURCE_ADAPTER, TYPE_OUTPUT_AMBIENT_ACTION
from .parser import build_message_envelope
from .schema_versions import AMBIENT_ACTION_SCHEMA_VERSION, AMBIENT_ACTION_STATE_SCHEMA_VERSION

AMBIENT_ACTION_STATE_EVENT = "desktop.ambient_action_state"
AMBIENT_ACTION_DISCONNECTED_EVENT = "desktop.ambient_action_disconnected"
_SOURCES = ("local", "material_composition")
_LIFECYCLE_PHASES = ("admitted", "completed", "released", "failed", "rejected")
_MAX_ACTION_ID_LENGTH = 256
_MAX_REASON_LENGTH = 256


def build_ambient_action(
    *,
    action_id: str,
    expires_at_epoch_ms: int,
    plan: Mapping[str, Any],
    turn_id: str | None = None,
    message_id: str | None = None,
    composition: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": AMBIENT_ACTION_SCHEMA_VERSION,
        "action_id": action_id,
        "source": "material_composition" if composition is not None else "local",
        "expires_at_epoch_ms": expires_at_epoch_ms,
        "plan": dict(plan),
    }
    if composition is not None:
        payload.update(
            recipe_id=composition["recipe_id"],
            fragment_ids=composition["fragment_ids"],
            atom_ids=composition["atom_ids"],
        )
    return build_message_envelope(
        TYPE_OUTPUT_AMBIENT_ACTION,
        source=SOURCE_ADAPTER,
        turn_id=turn_id,
        message_id=message_id if turn_id is not None else action_id,
        payload=payload,
    )


def validate_ambient_action_state(payload: Mapping[str, Any]) -> None:
    if payload.get("schema_version") != AMBIENT_ACTION_STATE_SCHEMA_VERSION:
        raise ValueError("ambient_action_state_schema_invalid")
    kind = payload.get("kind")
    if kind == "context":
        _validate_context(payload)
        return
    if kind == "lifecycle":
        _validate_lifecycle(payload)
        return
    raise ValueError("ambient_action_state_kind_invalid")


def _validate_context(payload: Mapping[str, Any]) -> None:
    expected = {
        "schema_version",
        "kind",
        "connection_ready",
        "model_ready",
        "ambient_motion_enabled",
        "audio_playing",
        "speech_input_active",
        "conversation_preparing",
        "conversation_active",
        "manual_preview_active",
        "model_id",
        "profile_id",
        "profile_revision",
        "catalog_source_hash",
    }
    if set(payload) != expected:
        raise ValueError("ambient_action_context_fields_invalid")
    for key in (
        "connection_ready",
        "model_ready",
        "ambient_motion_enabled",
        "audio_playing",
        "speech_input_active",
        "conversation_preparing",
        "conversation_active",
        "manual_preview_active",
    ):
        if not isinstance(payload.get(key), bool):
            raise ValueError(f"ambient_action_context_{key}_invalid")
    for key in ("model_id", "profile_id", "catalog_source_hash"):
        value = payload.get(key)
        if value is not None and (
            not isinstance(value, str) or not value.strip() or len(value) > 256
        ):
            raise ValueError(f"ambient_action_context_{key}_invalid")
    revision = payload.get("profile_revision")
    if revision is not None and (type(revision) is not int or revision < 1):
        raise ValueError("ambient_action_context_profile_revision_invalid")
    identity = (payload.get("model_id"), payload.get("profile_id"), revision)
    if any(value is None for value in identity) and not all(
        value is None for value in identity
    ):
        raise ValueError("ambient_action_context_profile_identity_incomplete")


def _validate_lifecycle(payload: Mapping[str, Any]) -> None:
    required = {"schema_version", "kind", "action_id", "source", "phase"}
    optional = {"duration_ms", "reason"}
    if not required.issubset(payload) or set(payload) - required - optional:
        raise ValueError("ambient_action_lifecycle_fields_invalid")
    action_id = payload.get("action_id")
    if (
        not isinstance(action_id, str)
        or not action_id.strip()
        or len(action_id) > _MAX_ACTION_ID_LENGTH
    ):
        raise ValueError("ambient_action_lifecycle_action_id_invalid")
    if payload.get("source") not in _SOURCES:
        raise ValueError("ambient_action_lifecycle_source_invalid")
    if payload.get("phase") not in _LIFECYCLE_PHASES:
        raise ValueError("ambient_action_lifecycle_phase_invalid")
    duration = payload.get("duration_ms")
    admitted = payload["phase"] == "admitted"
    if admitted and (type(duration) is not int or not 300 <= duration <= 120_000):
        raise ValueError("ambient_action_lifecycle_duration_invalid")
    if not admitted and "duration_ms" in payload:
        raise ValueError("ambient_action_lifecycle_unexpected_duration")
    reason = payload.get("reason")
    if "reason" in payload and (
        payload["phase"] in {"admitted", "completed"}
        or not isinstance(reason, str) or not reason.strip() or len(reason) > _MAX_REASON_LENGTH
    ):
        raise ValueError("ambient_action_lifecycle_reason_invalid")
