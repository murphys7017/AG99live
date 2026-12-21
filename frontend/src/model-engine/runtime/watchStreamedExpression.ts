import { watch } from "vue";
import type { ModelEnginePlanStartedEvent } from "./contracts.js";
import type { TurnPlaybackSessionPort } from "../../turn-playback/sessionStorePort.js";
import type { MotionPlanPayload } from "../../types/protocol.js";
import type { Live2dRuntimePort } from "../../live2d/runtimePort.js";
import { parseSemanticParameterPlan } from "../planParser.js";

export function watchStreamedExpression(
  event: ModelEnginePlanStartedEvent,
  store: TurnPlaybackSessionPort,
  runtime: Live2dRuntimePort,
) {
  if (event.playbackOrigin !== "conversation" || event.executionKind !== "parameter_plan"
    || event.payloadKind !== "parameter_plan") return null;
  const session = store.getSession(event.turnId);
  const segment = session?.segments.get(event.messageId);
  const stream = segment?.incremental?.streams.motion;
  const incremental = segment?.incremental;
  if (!session || !segment || !stream || !incremental) return null;

  let appliedUntilMs = resolveActionEndMs(event.plan);
  const stop = watch(
    () => [segment.motion.payload, stream.status, session.interrupted, segment.audio.terminal] as const,
    ([payload, status, interrupted, audio]) => {
      const playable = !interrupted && (audio === "idle" || audio === "absent");
      const open = status === "open" && playable;
      runtime.updateDirectParameterStream(event.runId, open);
      if (!payload || payload.kind !== "parameter_plan" || !playable
        || status === "failed" || status === "cancelled"
        || incremental.motionAnchor !== "segment_start") return;
      const parsedPlan = parseSemanticParameterPlan(payload.plan);
      if (!parsedPlan.ok) return;
      const plan = parsedPlan.value;
      if (!hasMatchingPlanIdentity(plan, event.plan)) return;
      const nextUntilMs = resolveActionEndMs(plan);
      if (nextUntilMs <= appliedUntilMs) return;
      if (runtime.updateDirectParameterStream(event.runId, open, plan, appliedUntilMs)) {
        appliedUntilMs = nextUntilMs;
      }
    }, { immediate: true },
  );
  return {
    runId: event.runId,
    steps: () => appliedUntilMs,
    stop() {
      stop();
      runtime.updateDirectParameterStream(event.runId, false);
    },
  };
}

function resolveActionEndMs(plan: MotionPlanPayload): number {
  return Math.max(0, plan.timing.duration_ms - plan.timing.blend_out_ms);
}

function hasMatchingPlanIdentity(
  candidate: MotionPlanPayload,
  initial: MotionPlanPayload,
): boolean {
  return candidate.model_id === initial.model_id
    && candidate.profile_id === initial.profile_id
    && candidate.profile_revision === initial.profile_revision
    && candidate.mode === initial.mode;
}
