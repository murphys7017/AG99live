const IDLE_ROLES = [
  "root",
  "pelvis",
  "spine",
  "left_shoulder",
  "right_shoulder",
  "left_upper_arm",
  "right_upper_arm",
  "left_forearm",
  "right_forearm",
  "left_hand",
  "right_hand",
  "neck",
  "head",
  "blink",
  "viseme_a",
  "viseme_e",
  "viseme_i",
  "viseme_o",
  "viseme_u",
  "smile",
  "wink_left",
  "wink_right",
  "mouth_corner_up",
  "mouth_corner_down",
] as const;
type IdleRole = typeof IDLE_ROLES[number];

interface PmxIdleTarget {
  name: string;
  index: number;
}

export interface PmxPresentationProfile {
  facingYawDegrees: number;
  targetYBias: number;
  framingMargin: number;
}

export interface PmxIdleProfile {
  targets: Partial<Record<IdleRole, PmxIdleTarget>>;
  presentation: PmxPresentationProfile;
}

const DEFAULT_PRESENTATION: PmxPresentationProfile = {
  // PMX assets use the opposite viewing direction from the initial camera
  // used by the renderer. Keep this as a profile value so individual models
  // can override it without changing the renderer.
  facingYawDegrees: 180,
  targetYBias: 0.52,
  framingMargin: 1.18,
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export async function fetchPmxIdleProfile(
  modelUrl: string,
  signal: AbortSignal,
): Promise<PmxIdleProfile> {
  const url = new URL(modelUrl);
  url.pathname += ".profile.json";
  url.hash = "";
  const response = await fetch(url, { signal });
  if (!response.ok) throw new Error(`pmx_profile_http_${response.status}`);
  const payload: unknown = await response.json();
  if (!isRecord(payload)
    || payload.schema_version !== "avatar3d_profile.v1"
    || payload.status !== "resolved"
    || typeof payload.profile_id !== "string" || !payload.profile_id.trim()
    || typeof payload.profile_revision !== "number"
    || !Number.isSafeInteger(payload.profile_revision) || payload.profile_revision < 1
    || typeof payload.source_hash !== "string" || !payload.source_hash
    || !isRecord(payload.resolved_mappings)) {
    throw new Error("pmx_resolved_profile_invalid");
  }
  const targets: PmxIdleProfile["targets"] = {};
  for (const role of IDLE_ROLES) {
    const target = payload.resolved_mappings[role];
    if (target === undefined) continue;
    if (!isRecord(target)
      || typeof target.target_name !== "string" || !target.target_name.trim()
      || typeof target.target_index !== "number"
      || !Number.isSafeInteger(target.target_index) || target.target_index < 0) {
      throw new Error(`pmx_idle_mapping_invalid:${role}`);
    }
    targets[role] = { name: target.target_name, index: target.target_index };
  }
  const rawPresentation = payload.presentation;
  const presentation = isRecord(rawPresentation)
    ? {
      facingYawDegrees: readFiniteNumber(
        rawPresentation.facing_yaw_degrees,
        DEFAULT_PRESENTATION.facingYawDegrees,
        -360,
        360,
      ),
      targetYBias: readFiniteNumber(
        rawPresentation.target_y_bias,
        DEFAULT_PRESENTATION.targetYBias,
        0.2,
        0.8,
      ),
      framingMargin: readFiniteNumber(
        rawPresentation.framing_margin,
        DEFAULT_PRESENTATION.framingMargin,
        1,
        2,
      ),
    }
    : DEFAULT_PRESENTATION;
  return { targets, presentation };
}

function readFiniteNumber(
  value: unknown,
  fallback: number,
  minimum: number,
  maximum: number,
): number {
  const number = Number(value);
  return Number.isFinite(number)
    ? Math.max(minimum, Math.min(maximum, number))
    : fallback;
}
