"""Schedule turnless ambient candidates from Adapter-owned model state."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from uuid import uuid4

from astrbot.api import logger

from ..motion.compiler import MotionPlanService
from ..motion.material_composer import MaterialMotionComposer
from ..protocol.ambient_action import build_ambient_action
from ..protocol.schema_versions import MOTION_INTENT_V4_SCHEMA_VERSION

_BLOCKING_CONTEXT = (
    "audio_playing",
    "speech_input_active",
    "conversation_preparing",
    "conversation_active",
    "manual_preview_active",
)
_LOCAL_GESTURES = (
    ("soft_sway", "calm", 4_800, 0.52, {"head_yaw", "head_roll", "body_yaw", "body_roll"}),
    ("small_glance", "attentive", 4_200, 0.46, {"gaze_x", "head_yaw"}),
    ("relaxed_sway", "resting", 5_600, 0.46, {"body_yaw", "body_roll"}),
)
_MATERIAL_RECIPES = ("calm_companion", "speech_gap")


class AmbientMotionScheduler:
    """Use desktop facts to schedule; the desktop alone admits and plays plans."""

    def __init__(
        self,
        *,
        composer: MaterialMotionComposer,
        plans: MotionPlanService,
        is_available: Callable[[], bool],
        send_json: Callable[[dict[str, Any]], Awaitable[bool]],
    ) -> None:
        self._composer = composer
        self._plans = plans
        self._is_available = is_available
        self._send_json = send_json
        self._wake = asyncio.Event()
        self._desktop: Mapping[str, Any] = {}
        self._next_local_at = float("inf")
        self._last_material_at = float("-inf")
        self._last_material_recipe: str | None = None
        self._sequence = 0
        self._admitted_count = 0
        # One outstanding offer per source, solely for scheduling on admission.
        self._offers: dict[str, tuple[str, str | None]] = {}
        self._context_generation = 0

    def reset(self) -> None:
        self._desktop = {}
        self._reset_policy()

    def _reset_policy(self) -> None:
        self._next_local_at = time.monotonic() + 1.5
        self._last_material_at = float("-inf")
        self._last_material_recipe = None
        self._sequence = 0
        self._admitted_count = 0
        self._offers.clear()
        self._context_generation += 1
        self._wake.set()

    @staticmethod
    def _identity(state: Mapping[str, Any]) -> tuple[Any, ...]:
        return tuple(state.get(key) for key in (
            "model_id", "profile_id", "profile_revision", "catalog_source_hash",
        ))

    def update(self, state: Mapping[str, Any]) -> None:
        if state["kind"] == "context":
            if self._identity(state) != self._identity(self._desktop):
                self._reset_policy()
            elif state != self._desktop:
                self._context_generation += 1
                if not self._ready(state):
                    self._offers.clear()
            self._desktop = state
            self._wake.set()
            return

        offer = self._offers.get(state["source"])
        if offer is None or offer[0] != state["action_id"]:
            return
        del self._offers[state["source"]]
        if state["phase"] == "admitted":
            self._admitted_count += 1
            recipe_id = offer[1]
            if recipe_id is not None:
                self._last_material_at = time.monotonic()
                self._last_material_recipe = recipe_id
            self._next_local_at = time.monotonic() + max(5, state["duration_ms"] / 1000 + 1.8)
        self._wake.set()

    @staticmethod
    def _ready(state: Mapping[str, Any]) -> bool:
        return bool(
            state.get("connection_ready") and state.get("model_ready")
            and state.get("ambient_motion_enabled") and state.get("profile_id")
            and not any(state.get(key) for key in _BLOCKING_CONTEXT)
        )

    def ready(self) -> bool:
        return self._is_available() and self._ready(self._desktop)

    def _matches(self, plan: Mapping[str, Any]) -> bool:
        return (
            plan.get("model_id") == self._desktop.get("model_id")
            and plan.get("profile_id") == self._desktop.get("profile_id")
            and plan.get("profile_revision") == self._desktop.get("profile_revision")
        )

    async def run(self) -> None:
        while True:
            self._wake.clear()
            if not self.ready():
                # A desktop context change wakes us immediately. Recheck host-only
                # readiness at a low rate (e.g. after server Turn cleanup).
                delay = 2.5 if self._ready(self._desktop) else None
            else:
                delay = max(0, self._next_local_at - time.monotonic())
                if delay == 0:
                    self._next_local_at = time.monotonic() + 3.5
                    try:
                        await self._offer_local_action()
                    except Exception:
                        logger.exception("AG99live ambient candidate failed")
                    continue
            try:
                async with asyncio.timeout(delay):
                    await self._wake.wait()
            except TimeoutError:
                pass

    async def emit_recipe(self, recipe_id: str, *, expires_at: float) -> bool:
        if not self.ready():
            return False
        model = self._composer.selected_model()
        if model is None:
            return False
        action_id = f"ambient:{uuid4().hex}"
        generation = self._context_generation
        composition = await self._composer.compile_recipe_async(
            recipe_id=recipe_id,
            seed=f"ambient-material:{model['name']}:{action_id}",
            action_id=action_id,
            pacing="ambient",
            expected_model_id=model["name"],
        )
        if composition is None or generation != self._context_generation:
            return False
        return await self._offer(
            action_id, composition["plan"], expires_at, composition=composition,
        )

    async def _offer_local_action(self) -> None:
        model = self._composer.selected_model()
        if model is None:
            return
        profile = model.get("semantic_axis_profile")
        if not isinstance(profile, Mapping) or not self._matches({
            **profile, "profile_revision": profile.get("revision"),
        }):
            return
        self._sequence += 1
        sequence = self._sequence
        catalog = model.get("motion_material_catalog")
        if (
            isinstance(catalog, Mapping)
            and catalog.get("source_hash") == self._desktop.get("catalog_source_hash")
            and self._admitted_count > 0 and self._admitted_count % 3 == 0
            and time.monotonic() - self._last_material_at >= 30
        ):
            self._last_material_at = time.monotonic()
            recipe_id = _MATERIAL_RECIPES[sequence % len(_MATERIAL_RECIPES)]
            if recipe_id == self._last_material_recipe:
                recipe_id = _MATERIAL_RECIPES[(sequence + 1) % len(_MATERIAL_RECIPES)]
            generation = self._context_generation
            if await self.emit_recipe(recipe_id, expires_at=time.monotonic() + 6):
                return
            if generation != self._context_generation or not self.ready():
                return
        intent = _local_intent(profile, sequence)
        if intent is None:
            return
        action_id = f"ambient:{uuid4().hex}"
        result = self._plans.compile_motion_intent(
            intent,
            source="idle_motion",
            motion_source="local",
            assistant_text="",
            speech_active=False,
            sampling_identity={"turn_id": "ambient", "message_id": action_id},
        )
        if result.ok and result.plan is not None:
            await self._offer(action_id, result.plan, time.monotonic() + 6)

    async def _offer(
        self,
        action_id: str,
        plan: Mapping[str, Any],
        expires_at: float,
        *,
        composition: Mapping[str, Any] | None = None,
    ) -> bool:
        remaining = expires_at - time.monotonic()
        if remaining <= 0 or not self.ready() or not self._matches(plan):
            return False
        source = "local" if composition is None else "material_composition"
        recipe_id = composition["recipe_id"] if composition is not None else None
        offer = (action_id, recipe_id)
        self._offers[source] = offer
        sent = False
        try:
            sent = await self._send_json(build_ambient_action(
                action_id=action_id,
                plan=plan,
                expires_at_epoch_ms=int((time.time() + remaining) * 1000),
                composition=composition,
            ))
            return sent
        finally:
            if not sent and self._offers.get(source) == offer:
                del self._offers[source]


def _local_intent(profile: Mapping[str, Any], sequence: int) -> dict[str, Any] | None:
    template, emotion, duration, intensity, axis_ids = _LOCAL_GESTURES[
        sequence % len(_LOCAL_GESTURES)
    ]
    usable = sorted(
        (
            axis for axis in profile["axes"]
            if axis["id"] in axis_ids and axis["parameter_bindings"]
            and axis["control_role"] in {"primary", "hint", "ambient"}
        ),
        key=lambda axis: axis["id"],
    )
    neutrals: dict[str, float] = {}
    targets: dict[str, float] = {}
    for index in range(min(2, len(usable))):
        axis = usable[(sequence + index) % len(usable)]
        neutral = axis["neutral"]
        lower = max(axis["value_range"][0], axis["strong_range"][0])
        upper = min(axis["value_range"][1], axis["strong_range"][1])
        direction = 1 if (sequence + index) % 2 == 0 else -1
        room = upper - neutral if direction > 0 else neutral - lower
        if not math.isfinite(room) or room <= 0:
            continue
        value = neutral + direction * max(1, math.floor(room * intensity + 0.5))
        neutrals[axis["id"]] = neutral
        targets[axis["id"]] = min(upper, max(lower, value))
    if not targets:
        return None
    return {
        "schema_version": MOTION_INTENT_V4_SCHEMA_VERSION,
        "model_id": profile["model_id"],
        "profile_id": profile["profile_id"],
        "profile_revision": profile["revision"],
        "mode": "idle",
        "emotion_label": emotion,
        "intent_tags": ["ambient", "local", template],
        "duration_hint_ms": duration + sequence % 3 * 150,
        "motion_steps": [
            {"axis_values": neutrals, "duration_weight": 1},
            {"axis_values": targets, "duration_weight": 2},
            {"axis_values": neutrals, "duration_weight": 1},
        ],
    }
