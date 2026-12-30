import { onBeforeUnmount, onMounted, watch, type Ref } from "vue";
import { buildCursorGazeInput } from "../model-engine/runtime/interactionSway";
import type { ModelSummary } from "../types/protocol";
import type { Live2dRuntimePort } from "../live2d/runtimePort.js";
import { desktopHostPort } from "../desktop-bridge/desktopHostPort.js";
import { useCursorGazeSettings } from "./cursorGazeSettings";
import type { PmxPresentationController } from "../avatar3d/pmxPresentationController.js";

export function useCursorGaze(
  selectedModel: Ref<ModelSummary | null>,
  runtime: Live2dRuntimePort,
  onAttentionChanged?: (active: boolean) => void,
  listening?: Readonly<Ref<boolean>>,
  pmxRuntime?: PmxPresentationController,
  pmxActive?: Readonly<Ref<boolean>>,
  pmxRuntimeReady?: Readonly<Ref<boolean>>,
): void {
  const settings = useCursorGazeSettings();
  let timer: number | null = null;
  let candidate: { x: number; y: number } | null = null;
  let candidateSinceMs = 0;
  let stage: "eyes" | "full" | null = null;
  let hasEyeBindings = true;
  let mounted = false;
  let pollInFlight = false;
  let pollRevision = 0;

  function reportAttentionChanged(nextActive: boolean): void {
    try {
      onAttentionChanged?.(nextActive);
    } catch {
      console.warn("[CursorGaze] attention observer failed.");
    }
  }

  function canPoll(): boolean {
    return mounted
      && !listening?.value
      && settings.enabled
      && !document.hidden
      && (
        selectedModel.value !== null
        || (
          pmxActive?.value === true
          && pmxRuntimeReady?.value === true
          && pmxRuntime?.hasRuntime() === true
        )
      )
      && !!desktopHostPort.getApi()?.getPetCursorTarget;
  }

  function stop(): void {
    pollRevision += 1;
    if (timer !== null) {
      window.clearTimeout(timer);
      timer = null;
    }
    candidate = null;
    candidateSinceMs = 0;
    hasEyeBindings = true;
    runtime.stopInteractionGaze();
    pmxRuntime?.setGazeTarget(null);
    if (stage) reportAttentionChanged(false);
    stage = null;
  }

  async function poll(): Promise<void> {
    if (pollInFlight || !canPoll()) {
      return;
    }
    const model = selectedModel.value;
    const isPmx = pmxActive?.value === true
      && pmxRuntimeReady?.value === true
      && pmxRuntime?.hasRuntime() === true;
    const getCursorTarget = desktopHostPort.getApi()?.getPetCursorTarget;
    if ((!model && !isPmx) || !getCursorTarget) {
      return;
    }
    const revision = pollRevision;
    pollInFlight = true;
    try {
      const target = await getCursorTarget();
      if (
        revision !== pollRevision
        || !canPoll()
        || (!isPmx && selectedModel.value !== model)
      ) {
        return;
      }
      if (
        !target
        || !Number.isFinite(target.x)
        || !Number.isFinite(target.y)
        || !Number.isFinite(target.horizontalRatio)
        || !Number.isFinite(target.verticalRatio)
      ) {
        stop();
        return;
      }
      if (isPmx) {
        const now = performance.now();
        if (!candidate) {
          candidate = target;
          candidateSinceMs = now;
        }
        const moved = Math.hypot(
          target.x - candidate.x,
          target.y - candidate.y,
        ) > settings.stationaryDistancePx;
        if (moved) {
          candidate = target;
          candidateSinceMs = now;
        }
        const nextStage = now - candidateSinceMs >= settings.dwellMs ? "full" : "eyes";
        pmxRuntime?.setGazeTarget({
          horizontal: target.horizontalRatio * 2 - 1,
          vertical: target.verticalRatio * 2 - 1,
          strength: nextStage === "full" ? 1 : 0.55,
        });
        if (!stage) reportAttentionChanged(true);
        stage = nextStage;
        return;
      }
      if (!model) {
        stop();
        return;
      }
      if (stage && !runtime.updateInteractionGaze(target)) {
        stop();
        return;
      }
      if (stage === "full") return;

      const now = performance.now();
      if (!candidate) {
        candidate = target;
        candidateSinceMs = now;
        return;
      }
      const moved = Math.hypot(target.x - candidate.x, target.y - candidate.y) > settings.stationaryDistancePx;
      if (moved) {
        candidate = target;
        candidateSinceMs = now;
      }
      const nextStage = now - candidateSinceMs >= settings.dwellMs ? "full" : "eyes";
      if (nextStage === "eyes" && (!moved || stage === "eyes" || !hasEyeBindings)) return;
      const input = buildCursorGazeInput(model, target, nextStage);
      if (!input) {
        if (nextStage === "eyes") hasEyeBindings = false;
        return;
      }
      if (!runtime.startInteractionGaze(input)) return;
      const firstStage = stage === null;
      stage = nextStage;
      if (firstStage) reportAttentionChanged(true);
      console.info("[CursorGaze] gaze started.", {
        stage,
        axisId: input.axisId,
        target: input.target,
        bindingCount: input.bindings.length,
      });
    } catch {
      if (revision === pollRevision) stop();
    } finally {
      pollInFlight = false;
      schedulePoll();
    }
  }

  function schedulePoll(): void {
    if (
      timer !== null
      || pollInFlight
      || !canPoll()
    ) {
      return;
    }
    timer = window.setTimeout(() => {
      timer = null;
      void poll();
    }, settings.pollIntervalMs);
  }

  function start(): void {
    if (pmxActive?.value && pmxRuntimeReady?.value && pmxRuntime?.hasRuntime()) {
      void poll();
      return;
    }
    if (mounted && listening?.value && !document.hidden && selectedModel.value) {
      const input = buildCursorGazeInput(selectedModel.value, { horizontalRatio: 0, verticalRatio: 0.45 }, "listening");
      if (input && runtime.startInteractionGaze(input)) {
        stage = "eyes";
        reportAttentionChanged(true);
      }
      return;
    }
    if (!canPoll()) {
      return;
    }
    void poll();
  }

  function handleVisibilityChange(): void {
    if (document.hidden) {
      stop();
    } else {
      start();
    }
  }

  watch([
    selectedModel,
    () => listening?.value,
    () => pmxActive?.value,
    () => pmxRuntimeReady?.value,
  ], () => {
    stop();
    start();
  }, { flush: "sync" });

  watch(settings, () => {
    stop();
    start();
  }, { flush: "sync" });

  onMounted(() => {
    mounted = true;
    document.addEventListener("visibilitychange", handleVisibilityChange);
    start();
  });
  onBeforeUnmount(() => {
    mounted = false;
    document.removeEventListener("visibilitychange", handleVisibilityChange);
    stop();
  });
}
