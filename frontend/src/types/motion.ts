import type { SemanticMotionIntent } from "./protocol.js";

export interface ExpressionIntensityMetadata {
  level: 0 | 1 | 2 | 3;
  peakScore: number;
  primaryTravelPercent: number;
  secondaryTravelPercent: number;
}

export type NormalizedMotionPayload =
  {
    kind: "semantic_intent";
    intent: SemanticMotionIntent;
    expressionIntensity?: ExpressionIntensityMetadata;
  };

export type MotionPayloadNormalizationResult =
  | { ok: true; payload: NormalizedMotionPayload }
  | { ok: false; reason: string };

export type MotionPayloadNormalizer = (
  payload: unknown,
) => MotionPayloadNormalizationResult;
