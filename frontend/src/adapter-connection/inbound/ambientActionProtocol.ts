import type { AmbientActionCandidate } from "../../types/ambientAction.js";
import type { ProtocolEnvelope } from "../../types/protocol.js";
import { SCHEMA_AMBIENT_ACTION_V1 } from "../../types/protocolSchema.generated.js";
import { parseSemanticParameterPlan } from "../../model-engine/planParser.js";
import { asRecord } from "./payloadValidation.js";

export type AmbientActionEvent =
  | { turnId: null; messageId: string; candidate: AmbientActionCandidate }
  | {
    turnId: string;
    messageId: string;
    candidate: AmbientActionCandidate & {
      source: "material_composition";
      metadata: NonNullable<AmbientActionCandidate["metadata"]>;
    };
  };

const BASE_KEYS = ["schema_version", "action_id", "source", "expires_at_epoch_ms", "plan"];
const MATERIAL_KEYS = ["recipe_id", "fragment_ids", "atom_ids"];

function isBoundedId(value: unknown, limit = 256): value is string {
  return typeof value === "string" && value.length > 0
    && value.length <= limit && value.trim() === value;
}

function isIdList(value: unknown): value is string[] {
  return Array.isArray(value) && value.length <= 64 && value.every((id) => isBoundedId(id));
}

export function parseAmbientAction(envelope: ProtocolEnvelope<unknown>): AmbientActionEvent {
  const payload = asRecord(envelope.payload);
  if (!payload || payload.schema_version !== SCHEMA_AMBIENT_ACTION_V1
    || !isBoundedId(payload.action_id) || !isBoundedId(envelope.message_id)
    || (envelope.turn_id === null && envelope.message_id !== payload.action_id)
    || (envelope.turn_id !== null && !isBoundedId(envelope.turn_id))) {
    throw new Error("ambient_action_identity_invalid");
  }
  const source = payload.source;
  const keys = source === "local" ? BASE_KEYS : [...BASE_KEYS, ...MATERIAL_KEYS];
  const expiresAt = payload.expires_at_epoch_ms;
  if ((source !== "local" && source !== "material_composition")
    || Object.keys(payload).length !== keys.length
    || !keys.every((key) => Object.prototype.hasOwnProperty.call(payload, key))
    || typeof expiresAt !== "number" || !Number.isSafeInteger(expiresAt) || expiresAt <= 0) {
    throw new Error("ambient_action_payload_invalid");
  }
  const plan = parseSemanticParameterPlan(payload.plan);
  if (!plan.ok || plan.value.mode !== "idle") {
    throw new Error("ambient_action_parameter_plan_invalid");
  }
  const base = { id: payload.action_id, parameterPlan: plan.value, expiresAt };
  if (source === "local" && envelope.turn_id === null) {
    return { turnId: null, messageId: envelope.message_id, candidate: { ...base, source } };
  }
  if (source !== "material_composition" || !isBoundedId(payload.recipe_id, 80)
    || !isIdList(payload.fragment_ids) || !isIdList(payload.atom_ids)
    || !plan.value.parameters.some((parameter) => (parameter.keyframes?.length ?? 0) > 2)) {
    throw new Error("ambient_action_material_invalid");
  }
  const candidate = {
    ...base,
    source: "material_composition" as const,
    metadata: {
      recipeId: payload.recipe_id,
      fragmentIds: payload.fragment_ids,
      atomIds: payload.atom_ids,
    },
  };
  return envelope.turn_id === null
    ? { turnId: null, messageId: envelope.message_id, candidate }
    : { turnId: envelope.turn_id, messageId: envelope.message_id, candidate };
}
