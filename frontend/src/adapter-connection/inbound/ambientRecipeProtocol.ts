import type { ProtocolEnvelope } from "../../types/protocol.js";

export type AmbientMaterialRecipeId =
  | "calm_companion"
  | "quiet_thinking"
  | "gentle_acknowledge"
  | "tired_waiting"
  | "speech_gap";

export interface AmbientRecipeEvent {
  turnId: string | null;
  messageId: string;
  recipeId: AmbientMaterialRecipeId;
  expiresAt: number;
}

const AMBIENT_MATERIAL_RECIPE_IDS = new Set<AmbientMaterialRecipeId>([
  "calm_companion",
  "quiet_thinking",
  "gentle_acknowledge",
  "tired_waiting",
  "speech_gap",
]);

export function parseAmbientRecipe(
  envelope: ProtocolEnvelope<unknown>,
): AmbientRecipeEvent {
  const payload = envelope.payload;
  const turnId = envelope.turn_id;
  const messageId = typeof envelope.message_id === "string"
    ? envelope.message_id.trim()
    : "";
  if (envelope.type !== "output.ambient_recipe"
    || (turnId !== null && (typeof turnId !== "string" || !turnId.trim()))
    || !messageId
    || !payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw new Error("ambient_recipe_envelope_invalid");
  }

  const record = payload as Record<string, unknown>;
  if (Object.keys(record).sort().join() !== "expires_at_epoch_ms,recipe_id"
    || typeof record.recipe_id !== "string"
    || !AMBIENT_MATERIAL_RECIPE_IDS.has(record.recipe_id as AmbientMaterialRecipeId)
    || typeof record.expires_at_epoch_ms !== "number"
    || !Number.isFinite(record.expires_at_epoch_ms)) {
    throw new Error("ambient_recipe_payload_invalid");
  }

  return {
    turnId,
    messageId,
    recipeId: record.recipe_id as AmbientMaterialRecipeId,
    expiresAt: record.expires_at_epoch_ms,
  };
}
