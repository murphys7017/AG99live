import type {
  ModelSummary,
  MotionAxisValueStep,
  MotionPlanPayload,
  NormalizedSemanticMotionIntent,
} from "../../types/protocol.js";
import type { ModelEngineSettings } from "../settings.js";
import { normalizeModelEngineSettings } from "../settings.js";
import {
  composeMaterialMotion,
  type MaterialCompositionRecipeId,
} from "./materialMotionComposer.js";
import { compileMaterialMotionPlan } from "./materialMotionPlan.js";

export type MaterialMotionPacing = "ambient" | "interaction";
type MaterialMotionIntent = Extract<
  NormalizedSemanticMotionIntent,
  { motion_steps: MotionAxisValueStep[] }
>;

export type MaterialMotionActionResult =
  | {
    ok: true;
    recipeId: MaterialCompositionRecipeId;
    intent: MaterialMotionIntent;
    parameterPlan: MotionPlanPayload;
    fragmentIds: string[];
    atomIds: string[];
    diagnostics: string[];
  }
  | {
    ok: false;
    reason: string;
  };

export async function prepareMaterialMotionAction(options: {
  model: ModelSummary;
  recipeId: MaterialCompositionRecipeId;
  seed: string | number;
  allowedAxisIds: readonly string[];
  settings: Partial<ModelEngineSettings>;
  actionId: string;
  pacing: MaterialMotionPacing;
}): Promise<MaterialMotionActionResult> {
  const composition = composeMaterialMotion({
    model: options.model,
    recipeId: options.recipeId,
    seed: options.seed,
    allowedAxisIds: options.allowedAxisIds,
  });
  if (!composition.ok) {
    return { ok: false, reason: composition.reason };
  }

  const compiled = await compileMaterialMotionPlan({
    model: options.model,
    intent: composition.intent,
    curveTracks: composition.curveTracks,
    settings: normalizeModelEngineSettings(options.settings),
    actionId: options.actionId,
    pacing: options.pacing,
  });
  if (!compiled.ok) {
    return { ok: false, reason: compiled.reason };
  }

  return {
    ok: true,
    recipeId: composition.metadata.recipeId,
    intent: composition.intent,
    parameterPlan: compiled.plan,
    fragmentIds: [...composition.metadata.fragmentIds],
    atomIds: [...composition.metadata.atomIds],
    diagnostics: [
      ...composition.metadata.diagnostics,
      `curve_track_count:${composition.curveTracks.length}`,
    ],
  };
}
