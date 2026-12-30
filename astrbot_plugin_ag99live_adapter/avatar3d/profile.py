from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from .pmx_profile import (
    AVATAR3D_PROFILE_SCHEMA_VERSION,
    PROFILE_DIRECTORY,
    PROFILE_FILENAME,
    Avatar3dProfile,
    Avatar3dProfileError,
    build_pmx_asset_hash,
)

AVATAR3D_PROFILE_OVERRIDE_SCHEMA_VERSION = "avatar3d_profile_override.v1"
PROFILE_OVERRIDE_FILENAME = "3d_profile.override.json"


class ProfileMappingSelection(TypedDict):
    target_index: int
    target_name: str


class Avatar3dPresentationOverride(TypedDict):
    facing_yaw_degrees: float
    target_y_bias: float
    framing_margin: float


class Avatar3dProfileOverride(TypedDict):
    schema_version: str
    profile_id: str
    model_id: str
    source_hash: str
    base_profile_revision: int
    revision: int
    mappings: dict[str, ProfileMappingSelection]
    presentation: NotRequired[Avatar3dPresentationOverride]
    updated_at: NotRequired[str]


def load_pmx_profile(
    model_directory: Path,
    *,
    require_resolved: bool = False,
) -> Avatar3dProfile:
    """Load the generated PMX profile and apply its explicit override, if any."""

    model_directory = model_directory.expanduser().resolve()
    profile_path = model_directory / PROFILE_DIRECTORY / PROFILE_FILENAME
    try:
        profile_payload = json.loads(profile_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Avatar3dProfileError(
            f"Generated PMX profile was not found at `{profile_path}`."
        ) from None
    except (OSError, json.JSONDecodeError) as exc:
        raise Avatar3dProfileError(
            f"Failed to read PMX profile `{profile_path}`: {exc}"
        ) from exc

    if not isinstance(profile_payload, Mapping):
        raise Avatar3dProfileError("PMX profile must contain a JSON object.")
    generated_profile = _validate_generated_profile(profile_payload)
    current_source_hash = build_pmx_asset_hash(model_directory)
    if current_source_hash != generated_profile["source_hash"]:
        stale_profile = {
            **generated_profile,
            "status": "stale",
            "requires_review": True,
            "diagnostics": {
                **(
                    generated_profile["diagnostics"]
                    if isinstance(generated_profile.get("diagnostics"), Mapping)
                    else {}
                ),
                "current_source_hash": current_source_hash,
                "stale_reason": "model_assets_changed",
            },
        }
        if require_resolved:
            raise Avatar3dProfileError(
                "PMX profile source_hash is stale; regenerate the profile before runtime use."
            )
        return stale_profile  # type: ignore[return-value]

    override_path = model_directory / PROFILE_DIRECTORY / PROFILE_OVERRIDE_FILENAME
    if not override_path.exists():
        if require_resolved:
            raise Avatar3dProfileError(
                "PMX profile requires an explicit profile override before runtime use."
            )
        return generated_profile

    try:
        override_payload = json.loads(override_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Avatar3dProfileError(
            f"Failed to read PMX profile override `{override_path}`: {exc}"
        ) from exc
    return resolve_pmx_profile(generated_profile, override_payload)


def write_pmx_profile_override(
    override: Mapping[str, Any],
    *,
    model_directory: Path,
) -> Path:
    """Persist a validated manual mapping override beside a PMX profile."""

    normalized = validate_profile_override(override)
    output_path = model_directory / PROFILE_DIRECTORY / PROFILE_OVERRIDE_FILENAME
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_suffix(f"{output_path.suffix}.tmp")
    temporary_path.write_text(
        json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    temporary_path.replace(output_path)
    return output_path


def resolve_pmx_profile(
    generated_profile: Mapping[str, Any],
    override: Mapping[str, Any],
) -> Avatar3dProfile:
    """Resolve generated candidates using only explicit, reviewed selections."""

    generated = _validate_generated_profile(generated_profile)
    normalized_override = validate_profile_override(override)

    for field_name in ("profile_id", "model_id", "source_hash"):
        if normalized_override[field_name] != generated[field_name]:
            raise Avatar3dProfileError(
                f"Profile override {field_name} does not match the generated PMX profile."
            )
    if normalized_override["base_profile_revision"] != generated["profile_revision"]:
        raise Avatar3dProfileError(
            "Profile override base_profile_revision does not match the generated profile."
        )

    resolved_mappings: dict[str, dict[str, Any]] = {}
    for role, selection in normalized_override["mappings"].items():
        candidates = generated["mappings"].get(role)
        if not isinstance(candidates, list):
            raise Avatar3dProfileError(
                f"Profile override contains an unknown mapping role `{role}`."
            )
        candidate = next(
            (
                item
                for item in candidates
                if item["target_index"] == selection["target_index"]
                and item["target_name"] == selection["target_name"]
            ),
            None,
        )
        if candidate is None:
            raise Avatar3dProfileError(
                f"Profile override selection for `{role}` is not a generated candidate."
            )
        resolved_mappings[role] = dict(candidate)

    resolved = {
        **generated,
        "profile_revision": normalized_override["revision"],
        "status": "resolved",
        "requires_review": False,
        "updated_at": str(normalized_override.get("updated_at") or generated["updated_at"]),
        "resolved_mappings": resolved_mappings,
        "resolution": {
            "schema_version": AVATAR3D_PROFILE_OVERRIDE_SCHEMA_VERSION,
            "override_revision": normalized_override["revision"],
            "base_profile_revision": normalized_override["base_profile_revision"],
        },
    }
    if "presentation" in normalized_override:
        resolved["presentation"] = normalized_override["presentation"]
    return resolved


def validate_profile_override(value: Mapping[str, Any]) -> Avatar3dProfileOverride:
    """Validate the small, explicit contract used for manual PMX mapping."""

    if not isinstance(value, Mapping):
        raise Avatar3dProfileError("PMX profile override must contain a JSON object.")
    schema_version = str(value.get("schema_version") or "").strip()
    if schema_version != AVATAR3D_PROFILE_OVERRIDE_SCHEMA_VERSION:
        raise Avatar3dProfileError(
            f"Unsupported PMX profile override schema: {schema_version or '<empty>'}."
        )

    profile_id = _require_text(value.get("profile_id"), "profile_id")
    model_id = _require_text(value.get("model_id"), "model_id")
    source_hash = _require_text(value.get("source_hash"), "source_hash")
    base_profile_revision = _positive_int(
        value.get("base_profile_revision"),
        "base_profile_revision",
    )
    revision = _positive_int(value.get("revision"), "revision")
    if revision <= base_profile_revision:
        raise Avatar3dProfileError(
            "Profile override revision must be newer than base_profile_revision."
        )

    raw_mappings = value.get("mappings")
    if not isinstance(raw_mappings, Mapping) or not raw_mappings:
        raise Avatar3dProfileError("Profile override mappings must be a non-empty object.")
    mappings: dict[str, ProfileMappingSelection] = {}
    for raw_role, raw_selection in raw_mappings.items():
        role = str(raw_role).strip()
        if not role:
            raise Avatar3dProfileError("Profile override mapping role cannot be empty.")
        if not isinstance(raw_selection, Mapping):
            raise Avatar3dProfileError(
                f"Profile override mapping `{role}` must be an object."
            )
        target_name = _require_text(raw_selection.get("target_name"), f"{role}.target_name")
        target_index = _non_negative_int(
            raw_selection.get("target_index"),
            f"{role}.target_index",
        )
        mappings[role] = {
            "target_index": target_index,
            "target_name": target_name,
        }

    normalized: Avatar3dProfileOverride = {
        "schema_version": AVATAR3D_PROFILE_OVERRIDE_SCHEMA_VERSION,
        "profile_id": profile_id,
        "model_id": model_id,
        "source_hash": source_hash,
        "base_profile_revision": base_profile_revision,
        "revision": revision,
        "mappings": mappings,
    }
    raw_presentation = value.get("presentation")
    if raw_presentation is not None:
        if not isinstance(raw_presentation, Mapping):
            raise Avatar3dProfileError("Profile override presentation must be an object.")
        normalized["presentation"] = {
            "facing_yaw_degrees": _bounded_float(
                raw_presentation.get("facing_yaw_degrees"),
                "presentation.facing_yaw_degrees",
                -360,
                360,
            ),
            "target_y_bias": _bounded_float(
                raw_presentation.get("target_y_bias"),
                "presentation.target_y_bias",
                0.2,
                0.8,
            ),
            "framing_margin": _bounded_float(
                raw_presentation.get("framing_margin"),
                "presentation.framing_margin",
                1,
                2,
            ),
        }
    updated_at = value.get("updated_at")
    if updated_at is not None:
        normalized["updated_at"] = _require_text(updated_at, "updated_at")  # type: ignore[typeddict-item]
    return normalized


def _validate_generated_profile(value: Mapping[str, Any]) -> Avatar3dProfile:
    if not isinstance(value, Mapping):
        raise Avatar3dProfileError("Generated PMX profile must contain a JSON object.")
    required = (
        "schema_version",
        "profile_id",
        "model_id",
        "model_kind",
        "source_hash",
        "profile_revision",
        "status",
        "requires_review",
        "asset",
        "capabilities",
        "bones",
        "morphs",
        "mappings",
    )
    missing = [field for field in required if field not in value]
    if missing:
        raise Avatar3dProfileError(
            "Generated PMX profile is missing required fields: "
            + ", ".join(missing)
            + "."
        )
    if value["schema_version"] != AVATAR3D_PROFILE_SCHEMA_VERSION:
        raise Avatar3dProfileError("Unsupported PMX profile schema version.")
    if value["model_kind"] != "pmx":
        raise Avatar3dProfileError("PMX profile model_kind must be `pmx`.")
    if not isinstance(value["profile_revision"], int) or isinstance(
        value["profile_revision"], bool
    ):
        raise Avatar3dProfileError("PMX profile_revision must be an integer.")
    if value["profile_revision"] < 1:
        raise Avatar3dProfileError("PMX profile_revision must be positive.")
    if not isinstance(value["mappings"], Mapping):
        raise Avatar3dProfileError("PMX profile mappings must be an object.")
    for role, raw_candidates in value["mappings"].items():
        if not str(role).strip() or not isinstance(raw_candidates, list):
            raise Avatar3dProfileError(
                "Each PMX profile mapping role must contain a candidate array."
            )
        for candidate in raw_candidates:
            if not isinstance(candidate, Mapping):
                raise Avatar3dProfileError(
                    f"PMX profile mapping `{role}` contains a non-object candidate."
                )
            _require_text(candidate.get("target_name"), f"mappings.{role}.target_name")
            _non_negative_int(
                candidate.get("target_index"),
                f"mappings.{role}.target_index",
            )
    return dict(value)  # type: ignore[return-value]


def _require_text(value: Any, field_name: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise Avatar3dProfileError(f"Profile override `{field_name}` must be non-empty.")
    return normalized


def _positive_int(value: Any, field_name: str) -> int:
    number = _non_negative_int(value, field_name)
    if number < 1:
        raise Avatar3dProfileError(f"Profile override `{field_name}` must be positive.")
    return number


def _non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Avatar3dProfileError(
            f"Profile override `{field_name}` must be a non-negative integer."
        )
    return value


def _bounded_float(value: Any, field_name: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        raise Avatar3dProfileError(f"Profile override `{field_name}` must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise Avatar3dProfileError(f"Profile override `{field_name}` must be a number.") from None
    if number < minimum or number > maximum:
        raise Avatar3dProfileError(
            f"Profile override `{field_name}` must be between {minimum} and {maximum}."
        )
    return number
