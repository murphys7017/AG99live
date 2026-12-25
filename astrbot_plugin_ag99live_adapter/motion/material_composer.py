"""Compose registered Live2D motion materials into validated parameter plans."""

from __future__ import annotations

import asyncio
import json
import math
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from .compiler.service import MotionPlanService
from ..protocol.schema_versions import MOTION_INTENT_V4_SCHEMA_VERSION

_RECIPES: dict[str, dict[str, Any]] = {
    "calm_companion": {
        "emotion": "calm",
        "body": ("head_yaw", "head_roll", "body_yaw", "body_roll", "gaze_x", "gaze_y"),
        "overlay": ("breath", "gaze_x", "gaze_y"),
        "max_overlays": 2,
        "duration": (4200, 6000),
        "intensity": 0.72,
        "tags": ("idle", "calm", "soft", "companion"),
    },
    "quiet_thinking": {
        "emotion": "thinking",
        "body": ("head_yaw", "head_pitch", "head_roll", "gaze_x", "gaze_y"),
        "overlay": ("body_yaw", "body_roll", "breath"),
        "max_overlays": 2,
        "duration": (1000, 2800),
        "intensity": 0.64,
        "tags": ("think", "thinking", "idle", "wait"),
    },
    "gentle_acknowledge": {
        "emotion": "acknowledge",
        "body": ("head_pitch", "head_yaw", "body_pitch", "body_yaw"),
        "overlay": ("gaze_x", "gaze_y", "breath"),
        "max_overlays": 2,
        "duration": (700, 1900),
        "intensity": 0.70,
        "tags": ("nod", "agree", "gentle", "soft"),
    },
    "tired_waiting": {
        "emotion": "tired",
        "body": ("head_pitch", "head_roll", "body_pitch", "body_roll"),
        "overlay": ("breath", "gaze_x"),
        "max_overlays": 2,
        "duration": (1400, 3400),
        "intensity": 0.58,
        "tags": ("tired", "rest", "idle", "wait"),
    },
    "speech_gap": {
        "emotion": "speech_gap",
        "body": ("head_yaw", "head_roll", "gaze_x", "gaze_y"),
        "overlay": ("breath",),
        "max_overlays": 1,
        "duration": (3600, 4800),
        "intensity": 0.62,
        "tags": ("idle", "soft", "pause"),
    },
}
_EXCLUSIVE_CHANNELS = frozenset(
    {
        "mouth_smile",
        "mouth_open",
        "mouth_x",
        "eye_open_left",
        "eye_open_right",
        "eye_smile_left",
        "eye_smile_right",
        "brow_bias",
        "brow_left_detail",
        "brow_right_detail",
    }
)
_DIRECTIONAL_POLARITIES = frozenset(
    {
        "positive",
        "negative",
        "open_more",
        "close_more",
        "smile_more",
        "smile_less",
        "cycle",
        "balanced",
    }
)
_MAX_MOTION_ASSET_BYTES = 16 * 1024 * 1024
_MAX_MOTION_ASSET_CACHE = 8
_MAX_MOTION_CURVE_KEYFRAMES = 451
_MAX_MOTION_CURVE_SAMPLES = 451
AMBIENT_ACTION_AXIS_IDS = (
    "head_yaw",
    "head_roll",
    "body_yaw",
    "body_roll",
    "gaze_x",
)


class MaterialMotionComposer:
    """Use Adapter-owned model files and compiler snapshots for material plans."""

    def __init__(
        self,
        *,
        runtime_state: Any,
        motion_plan_service: MotionPlanService,
    ) -> None:
        self._runtime_state = runtime_state
        self._motion_plan_service = motion_plan_service
        self._asset_cache_lock = Lock()
        self._motion_assets: OrderedDict[
            tuple[str, str, str],
            dict[str, Any],
        ] = OrderedDict()

    def compile_recipe(
        self,
        *,
        recipe_id: str,
        seed: str | int,
        action_id: str,
        pacing: Literal["ambient", "interaction"],
        allowed_axis_ids: Sequence[str] | None = None,
        expected_model_id: str | None = None,
        sampling_identity: Mapping[str, str] | None = None,
    ) -> dict[str, Any] | None:
        recipe = _RECIPES.get(recipe_id)
        if recipe is None:
            return None
        model = self.selected_model()
        if not model:
            return None
        profile = model.get("semantic_axis_profile")
        catalog = model.get("motion_material_catalog")
        library = model.get("parameter_action_library")
        if not isinstance(profile, Mapping) or not isinstance(catalog, Mapping):
            return None
        model_id = str(model.get("name") or "").strip()
        if expected_model_id and model_id != expected_model_id:
            return None
        if (
            catalog.get("model_id") != profile.get("model_id")
            or catalog.get("profile_id") != profile.get("profile_id")
            or catalog.get("profile_revision") != profile.get("revision")
            or catalog.get("source_hash") != profile.get("source_hash")
        ):
            return None
        if allowed_axis_ids is None:
            if pacing == "ambient":
                allowed_axis_ids = AMBIENT_ACTION_AXIS_IDS
            else:
                allowed_axis_ids = tuple(
                    str(axis.get("id") or "")
                    for axis in profile.get("axes", [])
                    if isinstance(axis, Mapping)
                    and axis.get("control_role") in {"primary", "hint"}
                    and axis.get("parameter_bindings")
                )

        composition = _compose_material_motion(
            model=model,
            profile=profile,
            catalog=catalog,
            library=library,
            recipe_id=recipe_id,
            recipe=recipe,
            seed=str(seed),
            allowed_axis_ids=frozenset(allowed_axis_ids),
        )
        if composition is None:
            return None

        compile_source = "idle_motion" if pacing == "ambient" else "material_composition"
        compile_result = self._motion_plan_service.compile_motion_intent(
            composition["intent"],
            source=compile_source,
            motion_source="material_composition",
            assistant_text="",
            target_duration_ms=None,
            speech_active=pacing != "ambient",
            sampling_identity=sampling_identity or {
                "turn_id": "ambient" if pacing == "ambient" else "interaction",
                "message_id": action_id,
            },
        )
        if not compile_result.ok or compile_result.plan is None:
            return None

        plan = deepcopy(dict(compile_result.plan))
        tracks = self._load_curve_tracks(
            model_name=model_id,
            model=model,
            catalog=catalog,
            references=composition["curve_tracks"],
        )
        if tracks is None or len(tracks) != len(composition["curve_tracks"]):
            return None
        keyframes_by_parameter: dict[str, list[dict[str, Any]]] = {}
        for reference, curve in zip(composition["curve_tracks"], tracks):
            parameter = next(
                (
                    item
                    for item in plan.get("parameters", [])
                    if isinstance(item, Mapping)
                    and item.get("parameter_id") == reference["parameter_id"]
                    and item.get("axis_id") == reference["axis_id"]
                ),
                None,
            )
            if parameter is None or reference["parameter_id"] in keyframes_by_parameter:
                return None
            keyframes = _compile_curve_keyframes(curve, parameter, plan)
            if not keyframes:
                return None
            keyframes_by_parameter[str(reference["parameter_id"])] = keyframes

        plan["parameters"] = [
            {
                **dict(parameter),
                **(
                    {"keyframes": keyframes_by_parameter[str(parameter["parameter_id"])]}
                    if str(parameter.get("parameter_id") or "") in keyframes_by_parameter
                    else {}
                ),
            }
            for parameter in plan.get("parameters", [])
            if isinstance(parameter, Mapping)
        ]
        validated = self._motion_plan_service.validate_precompiled_plan(plan)
        if not validated.ok or validated.plan is None:
            return None
        return {
            "plan": dict(validated.plan),
            "recipe_id": recipe_id,
            "fragment_ids": list(composition["fragment_ids"]),
            "atom_ids": list(composition["atom_ids"]),
            "diagnostics": list(composition["diagnostics"]),
        }

    async def compile_recipe_async(self, **kwargs: Any) -> dict[str, Any] | None:
        return await asyncio.to_thread(self.compile_recipe, **kwargs)

    def selected_model(self) -> dict[str, Any] | None:
        model_info = getattr(self._runtime_state, "model_info", None)
        if not isinstance(model_info, Mapping):
            return None
        selected = str(model_info.get("selected_model") or "").strip()
        models = model_info.get("models")
        if not selected or not isinstance(models, list):
            return None
        return next(
            (
                model
                for model in models
                if isinstance(model, dict)
                and str(model.get("name") or "").strip() == selected
            ),
            None,
        )

    def _load_curve_tracks(
        self,
        *,
        model_name: str,
        model: Mapping[str, Any],
        catalog: Mapping[str, Any],
        references: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]] | None:
        constraints = model.get("constraints")
        motions = constraints.get("motions") if isinstance(constraints, Mapping) else None
        registered_files = {
            _normalize_relative_path(item.get("file"))
            for item in motions or []
            if isinstance(item, Mapping)
        }
        root = (Path(self._runtime_state.live2ds_dir) / model_name).resolve()
        sampled_tracks: list[dict[str, Any]] = []
        source_hash = str(catalog.get("source_hash") or "")
        for reference in references:
            source_file = _normalize_relative_path(reference.get("source_file"))
            if not source_file or source_file not in registered_files:
                return None
            path = (root / source_file).resolve()
            try:
                path.relative_to(root)
            except ValueError:
                return None
            cache_key = (model_name, source_hash, source_file)
            with self._asset_cache_lock:
                asset = self._motion_assets.get(cache_key)
                if asset is not None:
                    self._motion_assets.move_to_end(cache_key)
            if asset is None:
                asset = _load_motion_asset(path)
                if asset is None:
                    return None
                with self._asset_cache_lock:
                    self._motion_assets[cache_key] = asset
                    self._motion_assets.move_to_end(cache_key)
                    while len(self._motion_assets) > _MAX_MOTION_ASSET_CACHE:
                        self._motion_assets.popitem(last=False)

            segments = asset["curves"].get(reference.get("parameter_id"))
            if not segments:
                return None
            parsed = _parse_curve_segments(segments, asset["duration_ms"])
            window = reference.get("active_window")
            if parsed is None or not _valid_active_window(window):
                return None
            samples = _sample_curve(
                parsed,
                duration_ms=asset["duration_ms"],
                fps=asset["fps"],
            )
            if len(samples) < 2:
                return None
            sampled_tracks.append(
                {
                    "parameter_id": reference["parameter_id"],
                    "duration_ms": asset["duration_ms"],
                    "samples": samples,
                    "active_window": {
                        "start_ratio": float(window["start_ratio"]),
                        "end_ratio": float(window["end_ratio"]),
                    },
                }
            )
        return sampled_tracks


def _compose_material_motion(
    *,
    model: Mapping[str, Any],
    profile: Mapping[str, Any],
    catalog: Mapping[str, Any],
    library: Any,
    recipe_id: str,
    recipe: Mapping[str, Any],
    seed: str,
    allowed_axis_ids: frozenset[str],
) -> dict[str, Any] | None:
    axes = [
        axis
        for axis in profile.get("axes", [])
        if isinstance(axis, Mapping)
        and axis.get("control_role") in {"primary", "hint", "ambient"}
        and axis.get("parameter_bindings")
        and axis.get("id") in allowed_axis_ids
    ]
    axis_by_id = {str(axis["id"]): axis for axis in axes}
    if not axes:
        return None
    material_atoms = [
        atom for atom in catalog.get("atoms", []) if isinstance(atom, Mapping)
    ]
    material_fragments = [
        fragment
        for fragment in catalog.get("fragments", [])
        if isinstance(fragment, Mapping)
    ]
    raw_library_atoms = library.get("atoms") if isinstance(library, Mapping) else []
    library_by_id = {
        str(atom.get("id")): atom
        for atom in raw_library_atoms or []
        if isinstance(atom, Mapping) and str(atom.get("id") or "")
    }
    axis_ids = set(axis_by_id)
    reserved_channels = set(_EXCLUSIVE_CHANNELS)
    fragment_candidates = sorted(
        (
            fragment
            for fragment in material_fragments
            if _usable(fragment.get("status"))
            and _overlaps(fragment.get("channels"), recipe["body"])
            and _number(fragment.get("duration_ms"), 0) >= recipe["duration"][0] * 0.5
            and any(axis_id in axis_ids for axis_id in _text_list(fragment.get("axis_ids")))
            and not any(
                channel in reserved_channels
                for channel in _text_list(fragment.get("channels"))
            )
        ),
        key=lambda item: str(item.get("id") or ""),
    )
    if not fragment_candidates:
        return None

    random = _seeded_random(_seed_to_uint32(seed))
    preferred = [
        fragment
        for fragment in fragment_candidates
        if _overlaps(fragment.get("tags"), recipe["tags"])
    ]
    fragment_pool = preferred or fragment_candidates
    fragment = fragment_pool[min(int(random() * len(fragment_pool)), len(fragment_pool) - 1)]
    fragment_id = str(fragment.get("id") or "")
    fragment_parameters = set(_text_list(fragment.get("parameter_ids")))
    material_atom_by_id = {
        str(atom.get("id")): atom
        for atom in material_atoms
        if str(atom.get("id") or "")
    }
    body_atoms = [
        library_by_id[str(atom.get("id"))]
        for atom in material_atoms
        if str(atom.get("source_fragment_id") or "") == fragment_id
        and str(atom.get("parameter_id") or "") in fragment_parameters
        and _usable(atom.get("status"))
        and _directional(atom.get("semantic_polarity") or atom.get("polarity"))
        and any(axis_id in axis_ids for axis_id in _text_list(atom.get("axis_ids")))
        and (
            not str(atom.get("primary_channel") or "")
            or str(atom.get("primary_channel")) not in reserved_channels
        )
        and str(atom.get("id") or "") in library_by_id
    ]
    body_atoms.sort(
        key=lambda atom: (
            -_number(atom.get("score"), 0),
            str(atom.get("id") or ""),
        )
    )
    selected_atoms: list[Mapping[str, Any]] = []
    used_axes: set[str] = set()
    for atom in body_atoms:
        material = material_atom_by_id.get(str(atom.get("id") or ""))
        matched_axes = [
            axis_id for axis_id in _text_list(material.get("axis_ids") if material else [])
            if axis_id in axis_ids
        ]
        if any(axis_id in used_axes for axis_id in matched_axes):
            continue
        selected_atoms.append(atom)
        used_axes.update(matched_axes)
    if not selected_atoms:
        return None

    used_parameters = {
        str(atom.get("parameter_id") or "") for atom in selected_atoms
    }
    body_count = len(selected_atoms)
    overlay_candidates = sorted(
        (
            atom
            for atom in material_atoms
            if _usable(atom.get("status"))
            and _directional(atom.get("semantic_polarity") or atom.get("polarity"))
            and str(atom.get("id") or "") not in {
                str(item.get("id") or "") for item in selected_atoms
            }
            and any(axis_id in axis_ids for axis_id in _text_list(atom.get("axis_ids")))
            and str(atom.get("primary_channel") or "") in recipe["overlay"]
            and str(atom.get("primary_channel") or "") not in reserved_channels
            and not any(
                axis_id in used_axes
                for axis_id in _text_list(atom.get("axis_ids"))
                if axis_id in axis_ids
            )
            and str(atom.get("parameter_id") or "") not in used_parameters
        ),
        key=lambda item: str(item.get("id") or ""),
    )
    for atom in _shuffle(overlay_candidates, random):
        if len(selected_atoms) >= body_count + int(recipe["max_overlays"]):
            break
        if str(atom.get("id") or "") not in library_by_id:
            continue
        selected_atoms.append(library_by_id[str(atom["id"])])
        used_axes.update(
            axis_id
            for axis_id in _text_list(atom.get("axis_ids"))
            if axis_id in axis_ids
        )
        used_parameters.add(str(atom.get("parameter_id") or ""))

    axis_values: dict[str, float] = {}
    for index, atom in enumerate(selected_atoms):
        material = material_atom_by_id.get(str(atom.get("id") or ""))
        if material is None:
            continue
        direction = _resolve_direction(
            str(material.get("semantic_polarity") or material.get("polarity") or ""),
            index,
        )
        if direction == 0:
            continue
        for axis_id in _text_list(material.get("axis_ids")):
            axis = axis_by_id.get(axis_id)
            if axis is None or axis_id in axis_values:
                continue
            value_range = axis.get("value_range")
            strong_range = axis.get("strong_range")
            neutral = _number(axis.get("neutral"), float("nan"))
            if (
                not isinstance(value_range, list)
                or len(value_range) != 2
                or not isinstance(strong_range, list)
                or len(strong_range) != 2
                or not math.isfinite(neutral)
            ):
                continue
            lower = max(float(value_range[0]), float(strong_range[0]))
            upper = min(float(value_range[1]), float(strong_range[1]))
            room = upper - neutral if direction > 0 else neutral - lower
            if room <= 0:
                continue
            magnitude = max(
                1,
                round(room * _strength_ratio(atom.get("strength")) * float(recipe["intensity"])),
            )
            axis_values[axis_id] = _clamp(neutral + direction * magnitude, lower, upper)
    if not axis_values:
        return None

    duration_ms = _clamp(
        round(_number(fragment.get("duration_ms"), sum(recipe["duration"]) / 2)),
        int(recipe["duration"][0]),
        int(recipe["duration"][1]),
    )
    neutral_values = {
        axis_id: _number(axis_by_id[axis_id].get("neutral"), 50)
        for axis_id in axis_values
    }
    curve_tracks: list[dict[str, Any]] = []
    fragment_by_id = {
        str(item.get("id") or ""): item for item in material_fragments
    }
    for atom in selected_atoms:
        material = material_atom_by_id.get(str(atom.get("id") or ""))
        source_fragment = (
            fragment_by_id.get(str(material.get("source_fragment_id") or ""))
            if material
            else None
        )
        matched_axes = [
            axis_id
            for axis_id in _text_list(material.get("axis_ids") if material else [])
            if axis_id in axis_ids
        ]
        window = material.get("active_window") if material else None
        if (
            not material
            or not source_fragment
            or len(matched_axes) != 1
            or not isinstance(window, Mapping)
        ):
            return None
        curve_tracks.append(
            {
                "atom_id": str(atom.get("id") or ""),
                "parameter_id": str(material.get("parameter_id") or ""),
                "axis_id": matched_axes[0],
                "source_file": str(source_fragment.get("source_file") or ""),
                "active_window": {
                    "start_ratio": window.get("start_ratio"),
                    "end_ratio": window.get("end_ratio"),
                },
            }
        )
    profile_id = str(profile.get("profile_id") or "")
    profile_revision = profile.get("revision")
    model_id = str(profile.get("model_id") or "")
    if not profile_id or type(profile_revision) is not int or not model_id:
        return None
    return {
        "intent": {
            "schema_version": MOTION_INTENT_V4_SCHEMA_VERSION,
            "profile_id": profile_id,
            "profile_revision": profile_revision,
            "model_id": model_id,
            "mode": "idle",
            "intent_tags": ["material_composition", recipe_id],
            "emotion_label": str(recipe["emotion"]),
            "motion_steps": [
                {"axis_values": neutral_values, "ms": duration_ms // 4},
                {"axis_values": axis_values, "ms": duration_ms // 2},
                {
                    "axis_values": neutral_values,
                    "ms": duration_ms - duration_ms // 4 - duration_ms // 2,
                },
            ],
        },
        "fragment_ids": [fragment_id],
        "atom_ids": [str(atom.get("id") or "") for atom in selected_atoms],
        "diagnostics": [
            f"fragment_status:{fragment.get('status')}",
            f"atom_count:{len(selected_atoms)}",
            f"duration_ms:{duration_ms}",
        ],
        "curve_tracks": curve_tracks,
    }


def _load_motion_asset(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_MOTION_ASSET_BYTES:
            return None
        with path.open("r", encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, Mapping):
        return None
    meta = payload.get("Meta")
    raw_curves = payload.get("Curves")
    duration = _number(meta.get("Duration"), float("nan")) if isinstance(meta, Mapping) else float("nan")
    fps = _number(meta.get("Fps"), 30) if isinstance(meta, Mapping) else 30
    if not math.isfinite(duration) or duration <= 0 or not isinstance(raw_curves, list):
        return None
    curves: dict[str, list[Any]] = {}
    for item in raw_curves:
        if not isinstance(item, Mapping) or item.get("Target") != "Parameter":
            continue
        parameter_id = str(item.get("Id") or "").strip()
        segments = item.get("Segments")
        if not parameter_id or not isinstance(segments, list):
            continue
        if parameter_id in curves:
            return None
        curves[parameter_id] = segments
    return {
        "duration_ms": max(1, round(duration * 1000)),
        "fps": fps if fps > 0 else 30,
        "curves": curves,
    }


def _parse_curve_segments(raw: Sequence[Any], duration_ms: int) -> list[dict[str, Any]] | None:
    if len(raw) < 5:
        return None
    start_time = _finite_number(raw[0])
    start_value = _finite_number(raw[1])
    if start_time is None or start_value is None or start_time < 0 or start_time * 1000 > duration_ms:
        return None
    current = (start_time, start_value)
    result: list[dict[str, Any]] = []
    index = 2
    while index < len(raw):
        kind_value = _finite_number(raw[index])
        if kind_value is None or not kind_value.is_integer() or not 0 <= kind_value <= 3:
            return None
        kind = int(kind_value)
        if kind == 1:
            if index + 6 >= len(raw):
                return None
            control1 = _read_point(raw, index + 1)
            control2 = _read_point(raw, index + 3)
            end = _read_point(raw, index + 5)
            if (
                control1 is None
                or control2 is None
                or not _valid_end(current, end, duration_ms)
                or control1[0] < current[0]
                or control2[0] < control1[0]
                or control2[0] > end[0]
            ):
                return None
            result.append(
                {"kind": kind, "start": current, "control1": control1, "control2": control2, "end": end}
            )
            current = end
            index += 7
            continue
        if kind not in {0, 2, 3} or index + 2 >= len(raw):
            return None
        end = _read_point(raw, index + 1)
        if not _valid_end(current, end, duration_ms):
            return None
        result.append({"kind": kind, "start": current, "end": end})
        current = end
        index += 3
    return result or None


def _sample_curve(segments: Sequence[Mapping[str, Any]], *, duration_ms: int, fps: float) -> list[dict[str, float]]:
    rate = min(fps, 30)
    count = max(2, min(math.ceil(duration_ms / 1000 * rate) + 1, _MAX_MOTION_CURVE_SAMPLES, duration_ms + 1))
    return [
        {
            "at_ms": round(duration_ms * index / (count - 1)),
            "value": _evaluate_curve(segments, duration_ms * index / (count - 1) / 1000),
        }
        for index in range(count)
    ]


def _evaluate_curve(segments: Sequence[Mapping[str, Any]], at_seconds: float) -> float:
    if at_seconds <= segments[0]["start"][0]:
        return float(segments[0]["start"][1])
    for segment in segments:
        start_time, start_value = segment["start"]
        end_time, end_value = segment["end"]
        if at_seconds >= end_time:
            continue
        if end_time <= start_time:
            return float(end_value)
        if segment["kind"] == 0:
            return _interpolate(start_value, end_value, (at_seconds - start_time) / (end_time - start_time))
        if segment["kind"] == 1:
            control1 = segment["control1"]
            control2 = segment["control2"]
            low, high = 0.0, 1.0
            for _ in range(16):
                ratio = (low + high) / 2
                time_at_ratio = _cubic(start_time, control1[0], control2[0], end_time, ratio)
                if time_at_ratio < at_seconds:
                    low = ratio
                else:
                    high = ratio
            return _cubic(start_value, control1[1], control2[1], end_value, (low + high) / 2)
        return float(start_value if segment["kind"] == 2 else end_value)
    return float(segments[-1]["end"][1])


def _compile_curve_keyframes(
    curve: Mapping[str, Any],
    parameter: Mapping[str, Any],
    plan: Mapping[str, Any],
) -> list[dict[str, Any]] | None:
    timing = plan.get("timing")
    if not isinstance(timing, Mapping):
        return None
    activation = parameter.get("activation_at_ms")
    duration = timing.get("duration_ms")
    blend_out = timing.get("blend_out_ms")
    if any(type(value) is not int for value in (activation, duration, blend_out)):
        return None
    release_at = duration - blend_out
    active_duration = release_at - activation
    target_delta = _number(parameter.get("target_value"), 0) - _number(
        parameter.get("neutral_target_value"), 0
    )
    samples = curve["samples"]
    source_duration = int(curve["duration_ms"])
    if source_duration <= 0 or len(samples) < 2 or active_duration < 1 or abs(target_delta) < 1e-6:
        return None
    source_start = float(samples[0]["value"])
    window = curve["active_window"]
    active_start = source_duration * float(window["start_ratio"])
    active_end = source_duration * float(window["end_ratio"])
    active_values = [
        _sample_at(samples, active_start),
        *[
            float(sample["value"])
            for sample in samples
            if active_start <= float(sample["at_ms"]) <= active_end
        ],
        _sample_at(samples, (active_start + active_end) / 2),
        _sample_at(samples, active_end),
    ]
    peak_delta = max((value - source_start for value in active_values), key=abs, default=0)
    if abs(peak_delta) < 1e-6:
        return None
    count = max(
        2,
        min(math.ceil(active_duration / 1000 * 30) + 1, _MAX_MOTION_CURVE_KEYFRAMES),
    )
    target_neutral = _number(parameter.get("neutral_target_value"), 0)
    keyframes: list[dict[str, Any]] = [
        {
            "at_ms": activation,
            "transition_ms": 0,
            "target_value": target_neutral,
        }
    ]
    compiled_samples: list[tuple[int, float]] = []
    for index in range(count):
        ratio = index / (count - 1)
        source_at = source_duration * ratio
        source_value = _sample_at(samples, source_at)
        normalized = _clamp((source_value - source_start) / peak_delta, -1, 1)
        compiled_samples.append(
            (activation + round(active_duration * ratio), target_neutral + normalized * target_delta)
        )
    for previous, current in zip(compiled_samples, compiled_samples[1:]):
        keyframes.append(
            {
                "at_ms": previous[0],
                "transition_ms": current[0] - previous[0],
                "target_value": current[1],
            }
        )
    return keyframes


def _sample_at(samples: Sequence[Mapping[str, Any]], at_ms: float) -> float:
    if at_ms <= float(samples[0]["at_ms"]):
        return float(samples[0]["value"])
    for previous, following in zip(samples, samples[1:]):
        if at_ms > float(following["at_ms"]):
            continue
        duration = float(following["at_ms"]) - float(previous["at_ms"])
        if duration <= 0:
            return float(following["value"])
        ratio = (at_ms - float(previous["at_ms"])) / duration
        return float(previous["value"]) + (float(following["value"]) - float(previous["value"])) * ratio
    return float(samples[-1]["value"])


def _seed_to_uint32(seed: str) -> int:
    value = 2166136261
    encoded = seed.encode("utf-16-le", errors="surrogatepass")
    for index in range(0, len(encoded), 2):
        code_unit = encoded[index] | (encoded[index + 1] << 8)
        value = ((value ^ code_unit) * 16777619) & 0xFFFFFFFF
    return value


def _seeded_random(initial: int):
    state = initial or 1

    def next_value() -> float:
        nonlocal state
        state = ((state ^ (state >> 15)) * (1 | state)) & 0xFFFFFFFF
        state = (
            state
            ^ (
                state
                + ((state ^ (state >> 7)) * (61 | state) & 0xFFFFFFFF)
            )
        ) & 0xFFFFFFFF
        return ((state ^ (state >> 14)) & 0xFFFFFFFF) / 4294967296

    return next_value


def _shuffle(values: Sequence[Mapping[str, Any]], random) -> list[Mapping[str, Any]]:
    result = list(values)
    for index in range(len(result) - 1, 0, -1):
        swap = int(random() * (index + 1))
        result[index], result[swap] = result[swap], result[index]
    return result


def _resolve_direction(polarity: str, index: int) -> int:
    if polarity in {"positive", "open_more", "smile_more"}:
        return 1
    if polarity in {"negative", "close_more", "smile_less"}:
        return -1
    if polarity in {"cycle", "balanced"}:
        return 1 if index % 2 == 0 else -1
    return 0


def _strength_ratio(value: Any) -> float:
    return {"low": 0.45, "medium": 0.7, "high": 0.9}.get(str(value or ""), 0.35)


def _normalize_relative_path(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    pieces = [piece for piece in text.split("/") if piece not in {"", "."}]
    if not pieces or text.startswith("/") or any(piece == ".." for piece in pieces):
        return ""
    return "/".join(pieces)


def _read_point(values: Sequence[Any], start: int) -> tuple[float, float] | None:
    if start + 1 >= len(values):
        return None
    x = _finite_number(values[start])
    y = _finite_number(values[start + 1])
    return None if x is None or y is None else (x, y)


def _valid_end(
    current: tuple[float, float],
    end: tuple[float, float] | None,
    duration_ms: int,
) -> bool:
    return bool(end and end[0] >= current[0] and end[0] * 1000 <= duration_ms)


def _valid_active_window(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    start = _finite_number(value.get("start_ratio"))
    end = _finite_number(value.get("end_ratio"))
    return bool(start is not None and end is not None and 0 <= start < end <= 1)


def _finite_number(value: Any) -> float | None:
    if type(value) not in {int, float}:
        return None
    normalized = float(value)
    return normalized if math.isfinite(normalized) else None


def _number(value: Any, default: float) -> float:
    normalized = _finite_number(value)
    return default if normalized is None else normalized


def _text_list(value: Any) -> list[str]:
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        raw = value
    else:
        return []
    return [item.strip() for item in raw if isinstance(item, str) and item.strip()]


def _overlaps(left: Any, right: Sequence[str]) -> bool:
    right_set = set(right)
    return any(value in right_set for value in _text_list(left))


def _usable(value: Any) -> bool:
    return value in {"ambient_candidate", "compatible"}


def _directional(value: Any) -> bool:
    return value in _DIRECTIONAL_POLARITIES


def _interpolate(start: float, end: float, ratio: float) -> float:
    normalized = _clamp(ratio, 0, 1)
    return start + (end - start) * normalized


def _cubic(p0: float, p1: float, p2: float, p3: float, ratio: float) -> float:
    inverse = 1 - ratio
    return (
        inverse**3 * p0
        + 3 * inverse**2 * ratio * p1
        + 3 * inverse * ratio**2 * p2
        + ratio**3 * p3
    )


def _clamp(value: float, minimum: float, maximum: float) -> float:
    return min(max(value, minimum), maximum)
