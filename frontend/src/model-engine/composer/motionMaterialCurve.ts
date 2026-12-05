import type { ModelSummary } from "../../types/protocol.js";
import type { MaterialMotionCurveTrackReference } from "./materialMotionComposer.js";

export interface SampledMaterialMotionCurve {
  parameterId: string;
  durationMs: number;
  samples: Array<{ atMs: number; value: number }>;
  activeWindow: {
    startRatio: number;
    endRatio: number;
  };
}

export type MaterialMotionCurveLoadResult =
  | { ok: true; tracks: SampledMaterialMotionCurve[] }
  | { ok: false; reason: string };

interface CurveSegment {
  type: number;
  start: [number, number];
  control1?: [number, number];
  control2?: [number, number];
  end: [number, number];
}

interface ParsedMotionAsset {
  durationMs: number;
  fps: number;
  curves: Map<string, unknown[]>;
}

const motionAssetCache = new Map<string, Promise<ParsedMotionAsset>>();
const MAX_CACHED_MOTION_ASSETS = 8;
const MOTION_ASSET_LOAD_TIMEOUT_MS = 8_000;
const MAX_MOTION_CURVE_SAMPLE_COUNT = 451;

export async function loadMaterialMotionCurves(
  model: ModelSummary,
  references: readonly MaterialMotionCurveTrackReference[],
): Promise<MaterialMotionCurveLoadResult> {
  const assets = new Map<string, ParsedMotionAsset>();
  const tracks: SampledMaterialMotionCurve[] = [];
  try {
    for (const reference of references) {
      let asset = assets.get(reference.sourceFile);
      if (!asset) {
        const url = resolveMotionResourceUrl(model, reference.sourceFile);
        asset = await loadMotionAsset(model, url);
        assets.set(reference.sourceFile, asset);
      }
      const rawSegments = asset.curves.get(reference.parameterId);
      if (!rawSegments) {
        return {
          ok: false,
          reason: `material_motion_parameter_curve_missing:${reference.parameterId}`,
        };
      }
      const segments = parseCurveSegments(rawSegments, asset.durationMs);
      if (!segments) {
        return {
          ok: false,
          reason: `material_motion_curve_invalid:${reference.parameterId}`,
        };
      }
      const window = resolveActiveWindow(reference.activeWindow);
      if (!window) {
        return {
          ok: false,
          reason: `material_motion_active_window_invalid:${reference.atomId}`,
        };
      }
      const samples = sampleCurve(segments, asset.durationMs, asset.fps, 0, 1);
      if (samples.length < 2) {
        return {
          ok: false,
          reason: `material_motion_curve_samples_missing:${reference.parameterId}`,
        };
      }
      tracks.push({
        parameterId: reference.parameterId,
        durationMs: asset.durationMs,
        samples,
        activeWindow: window,
      });
    }
  } catch (error) {
    return {
      ok: false,
      reason: error instanceof Error
        ? error.message
        : "material_motion_curve_load_failed",
    };
  }
  return { ok: true, tracks };
}

function resolveMotionResourceUrl(model: ModelSummary, sourceFile: string): URL {
  const normalizedFile = normalizePath(sourceFile);
  if (
    !normalizedFile
    || normalizedFile.startsWith("/")
    || normalizedFile.split("/").some((segment) => segment === "..")
    || !model.constraints.motions.some((motion) => normalizePath(motion.file) === normalizedFile)
  ) {
    throw new Error("material_motion_file_not_registered");
  }
  const modelUrl = new URL(model.model_url);
  const modelDirectory = new URL(".", modelUrl);
  const resourceUrl = new URL(normalizedFile, modelDirectory);
  if (
    resourceUrl.origin !== modelUrl.origin
    || !resourceUrl.pathname.startsWith(modelDirectory.pathname)
  ) {
    throw new Error("material_motion_resource_url_outside_model");
  }
  return resourceUrl;
}

async function loadMotionAsset(
  model: ModelSummary,
  resourceUrl: URL,
): Promise<ParsedMotionAsset> {
  const cacheKey = [
    model.name,
    model.motion_material_catalog?.source_hash ?? "",
    model.semantic_axis_profile?.source_hash ?? "",
    resourceUrl.href,
  ].join(":");
  const cached = motionAssetCache.get(cacheKey);
  if (cached) return cached;

  const controller = new AbortController();
  const timeoutHandle = setTimeout(
    () => controller.abort(),
    MOTION_ASSET_LOAD_TIMEOUT_MS,
  );
  let pending: Promise<ParsedMotionAsset>;
  pending = fetch(resourceUrl, { cache: "no-cache", signal: controller.signal })
    .then(async (response) => {
      if (!response.ok) {
        throw new Error(`material_motion_resource_http_${response.status}`);
      }
      const payload: unknown = await response.json();
      return parseMotionAsset(payload);
    })
    .catch((error: unknown) => {
      if (motionAssetCache.get(cacheKey) === pending) {
        motionAssetCache.delete(cacheKey);
      }
      if (controller.signal.aborted) {
        throw new Error("material_motion_resource_load_timeout");
      }
      throw error;
    })
    .finally(() => {
      clearTimeout(timeoutHandle);
    });
  motionAssetCache.set(cacheKey, pending);
  while (motionAssetCache.size > MAX_CACHED_MOTION_ASSETS) {
    const oldestKey = motionAssetCache.keys().next().value;
    if (typeof oldestKey !== "string") break;
    motionAssetCache.delete(oldestKey);
  }
  return pending;
}

function parseMotionAsset(value: unknown): ParsedMotionAsset {
  if (!isRecord(value) || !isRecord(value.Meta) || !Array.isArray(value.Curves)) {
    throw new Error("material_motion_resource_schema_invalid");
  }
  const durationSeconds = finiteNumber(value.Meta.Duration);
  const fpsValue = finiteNumber(value.Meta.Fps);
  if (durationSeconds === null || durationSeconds <= 0) {
    throw new Error("material_motion_resource_duration_invalid");
  }
  const curves = new Map<string, unknown[]>();
  for (const item of value.Curves) {
    if (!isRecord(item) || item.Target !== "Parameter") continue;
    const parameterId = typeof item.Id === "string" ? item.Id.trim() : "";
    if (!parameterId || !Array.isArray(item.Segments)) continue;
    if (curves.has(parameterId)) {
      throw new Error(`material_motion_duplicate_parameter_curve:${parameterId}`);
    }
    curves.set(parameterId, item.Segments);
  }
  return {
    durationMs: Math.max(1, Math.round(durationSeconds * 1000)),
    fps: fpsValue !== null && fpsValue > 0 ? fpsValue : 30,
    curves,
  };
}

function parseCurveSegments(
  raw: unknown[],
  durationMs: number,
): CurveSegment[] | null {
  if (raw.length < 5) return null;
  const startTime = finiteNumber(raw[0]);
  const startValue = finiteNumber(raw[1]);
  if (
    startTime === null
    || startValue === null
    || startTime < 0
    || startTime * 1000 > durationMs
  ) return null;
  let current: [number, number] = [startTime, startValue];
  const segments: CurveSegment[] = [];
  for (let index = 2; index < raw.length;) {
    const type = finiteNumber(raw[index]);
    if (type === null || !Number.isInteger(type) || type < 0 || type > 3) return null;
    if (type === 0 && index + 2 < raw.length) {
      const end = readPoint(raw, index + 1);
      if (!isValidEndPoint(current, end, durationMs)) return null;
      segments.push({ type, start: current, end });
      current = end;
      index += 3;
      continue;
    }
    if (type === 1 && index + 6 < raw.length) {
      const control1 = readPoint(raw, index + 1);
      const control2 = readPoint(raw, index + 3);
      const end = readPoint(raw, index + 5);
      if (
        !control1
        || !control2
        || !isValidEndPoint(current, end, durationMs)
        || control1[0] < current[0]
        || control2[0] < control1[0]
        || control2[0] > end[0]
      ) return null;
      segments.push({ type, start: current, control1, control2, end });
      current = end;
      index += 7;
      continue;
    }
    if ((type === 2 || type === 3) && index + 2 < raw.length) {
      const end = readPoint(raw, index + 1);
      if (!isValidEndPoint(current, end, durationMs)) return null;
      segments.push({ type, start: current, end });
      current = end;
      index += 3;
      continue;
    }
    return null;
  }
  return segments.length > 0 ? segments : null;
}

function sampleCurve(
  segments: readonly CurveSegment[],
  durationMs: number,
  fps: number,
  startRatio: number,
  endRatio: number,
): Array<{ atMs: number; value: number }> {
  const startMs = durationMs * startRatio;
  const windowDurationMs = durationMs * (endRatio - startRatio);
  const sampleCount = Math.max(
    2,
    Math.min(
      Math.ceil((windowDurationMs / 1000) * Math.min(fps, 30)) + 1,
      MAX_MOTION_CURVE_SAMPLE_COUNT,
      Math.floor(windowDurationMs) + 1,
    ),
  );
  return Array.from({ length: sampleCount }, (_, index) => {
    const atMs = windowDurationMs * index / (sampleCount - 1);
    return {
      atMs: Math.round(atMs),
      value: evaluateCurveAtTime(segments, (startMs + atMs) / 1000),
    };
  });
}

function evaluateCurveAtTime(segments: readonly CurveSegment[], time: number): number {
  if (time <= segments[0].start[0]) return segments[0].start[1];
  for (const segment of segments) {
    const [startTime, startValue] = segment.start;
    const [endTime, endValue] = segment.end;
    if (time >= endTime) continue;
    if (endTime <= startTime) return endValue;
    if (segment.type === 0) {
      return interpolate(startValue, endValue, (time - startTime) / (endTime - startTime));
    }
    if (segment.type === 1 && segment.control1 && segment.control2) {
      return evaluateBezierSegment(segment, time);
    }
    return segment.type === 2 ? startValue : endValue;
  }
  return segments[segments.length - 1].end[1];
}

function evaluateBezierSegment(segment: CurveSegment, time: number): number {
  const control1 = segment.control1!;
  const control2 = segment.control2!;
  let low = 0;
  let high = 1;
  for (let index = 0; index < 16; index += 1) {
    const ratio = (low + high) / 2;
    const timeAtRatio = cubicBezier(
      segment.start[0],
      control1[0],
      control2[0],
      segment.end[0],
      ratio,
    );
    if (timeAtRatio < time) low = ratio;
    else high = ratio;
  }
  return cubicBezier(
    segment.start[1],
    control1[1],
    control2[1],
    segment.end[1],
    (low + high) / 2,
  );
}

function readPoint(values: unknown[], start: number): [number, number] | null {
  const time = finiteNumber(values[start]);
  const value = finiteNumber(values[start + 1]);
  return time === null || value === null ? null : [time, value];
}

function isValidEndPoint(
  current: [number, number],
  end: [number, number] | null,
  durationMs: number,
): end is [number, number] {
  return Boolean(
    end
    && end[0] >= current[0]
    && end[0] * 1000 <= durationMs
  );
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function cubicBezier(
  p0: number,
  p1: number,
  p2: number,
  p3: number,
  ratio: number,
): number {
  const inverse = 1 - ratio;
  return inverse ** 3 * p0
    + 3 * inverse ** 2 * ratio * p1
    + 3 * inverse * ratio ** 2 * p2
    + ratio ** 3 * p3;
}

function interpolate(start: number, end: number, ratio: number): number {
  const normalized = Math.max(0, Math.min(1, ratio));
  return start + (end - start) * normalized;
}

function normalizePath(value: string): string {
  return value.trim().replace(/\\/g, "/").replace(/^\.\/+/, "");
}

function resolveActiveWindow(
  value: MaterialMotionCurveTrackReference["activeWindow"],
): { startRatio: number; endRatio: number } | null {
  const startRatio = value?.startRatio;
  const endRatio = value?.endRatio;
  if (
    !Number.isFinite(startRatio)
    || !Number.isFinite(endRatio)
    || startRatio < 0
    || endRatio > 1
    || endRatio <= startRatio
  ) {
    return null;
  }
  return { startRatio, endRatio };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}
