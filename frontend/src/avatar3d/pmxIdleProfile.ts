const IDLE_ROLES = ["root", "pelvis", "spine", "head", "blink"] as const;
type IdleRole = typeof IDLE_ROLES[number];

interface PmxIdleTarget {
  name: string;
  index: number;
}

export interface PmxIdleProfile {
  targets: Partial<Record<IdleRole, PmxIdleTarget>>;
}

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
  return { targets };
}
