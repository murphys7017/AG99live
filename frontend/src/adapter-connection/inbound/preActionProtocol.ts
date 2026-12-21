import type { MotionPlanPayload, ProtocolEnvelope } from "../../types/protocol.js";
import { PRE_ACTION_SCHEMA_VERSION } from "../../types/protocolSchema.generated.js";
import { parseSemanticParameterPlan } from "../../model-engine/planParser.js";

export type PreActionEvent =
  | { action: "input"; turnId: string }
  | { action: "cancel"; turnId: string | null; requestId?: string }
  | { action: "ready"; turnId: string; requestId: string; motion: MotionPlanPayload; expiresAt: number };

export function parsePreAction(envelope: ProtocolEnvelope<unknown>): PreActionEvent {
  const p = envelope.payload as Record<string, unknown>;
  if (!envelope.turn_id || p.schema_version !== PRE_ACTION_SCHEMA_VERSION
    || typeof p.request_id !== "string" || !p.request_id.trim()
    || Object.keys(p).sort().join() !== ["schema_version", "request_id", "action", "motion", "expires_at_epoch_ms"].sort().join()) {
    throw new Error("pre_action_identity_invalid");
  }
  const requestId = p.request_id.trim();
  if (p.action === "cancel" && p.motion === null && p.expires_at_epoch_ms === null) {
    return { action: "cancel", turnId: envelope.turn_id, requestId };
  }
  if (p.action !== "ready" || typeof p.expires_at_epoch_ms !== "number"
    || !Number.isFinite(p.expires_at_epoch_ms)) throw new Error("pre_action_payload_invalid");
  const motion = parseSemanticParameterPlan(p.motion);
  if (!motion.ok) throw new Error(`pre_action_plan_invalid:${motion.reason}`);
  return { action: "ready", turnId: envelope.turn_id, requestId,
    motion: motion.value, expiresAt: p.expires_at_epoch_ms };
}
