import type {
  PmxExpressionState,
  PmxGazeTarget,
  PmxMouthSignal,
} from "./pmxActionRuntime";

export interface PmxPresentationRuntime {
  setGazeTarget(target: PmxGazeTarget | null): void;
  setMouthSignal(signal: PmxMouthSignal | null): void;
  setMouthSignalProvider(
    provider: (() => PmxMouthSignal | null) | null,
  ): void;
  setExpression(state: PmxExpressionState | null): void;
}

export interface PmxPresentationController extends PmxPresentationRuntime {
  bindRuntime(runtime: PmxPresentationRuntime | null): void;
  hasRuntime(): boolean;
}

export function createPmxPresentationController(): PmxPresentationController {
  let runtime: PmxPresentationRuntime | null = null;
  let gazeTarget: PmxGazeTarget | null = null;
  let mouthSignal: PmxMouthSignal | null = null;
  let mouthSignalProvider: (() => PmxMouthSignal | null) | null = null;
  let expression: PmxExpressionState | null = null;

  function bindRuntime(nextRuntime: PmxPresentationRuntime | null): void {
    runtime?.setGazeTarget(null);
    runtime?.setMouthSignal(null);
    runtime?.setMouthSignalProvider(null);
    runtime?.setExpression(null);
    runtime = nextRuntime;
    if (!runtime) return;
    runtime.setGazeTarget(gazeTarget);
    runtime.setMouthSignal(mouthSignal);
    runtime.setMouthSignalProvider(mouthSignalProvider);
    runtime.setExpression(expression);
  }

  return {
    bindRuntime,
    hasRuntime: () => runtime !== null,
    setGazeTarget(target) {
      gazeTarget = target;
      runtime?.setGazeTarget(target);
    },
    setMouthSignal(signal) {
      mouthSignal = signal;
      runtime?.setMouthSignal(signal);
    },
    setMouthSignalProvider(provider) {
      mouthSignalProvider = provider;
      runtime?.setMouthSignalProvider(provider);
    },
    setExpression(state) {
      expression = state;
      runtime?.setExpression(state);
    },
  };
}
