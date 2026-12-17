import type {
  ProtocolEnvelope,
  SystemModelSyncPayload,
  SystemMotionTuningSamplesStatePayload,
} from "../../types/protocol.js";
import type { InboundAdapterEvent } from "./inboundEvents.js";

export interface InboundFeatureDispatchState {
  statusMessage: string;
  lastError: string;
}

export interface InboundFeatureDispatchDeps {
  state: InboundFeatureDispatchState;
  pushHistory: (role: string, text: string) => void;
  modelSyncAdapter: {
    applyModelSyncMessage: (envelope: ProtocolEnvelope<SystemModelSyncPayload>) => void;
  } | null;
  motionTuningAdapter: { applyMotionTuningSamplesState: (envelope: ProtocolEnvelope<SystemMotionTuningSamplesStatePayload>) => void } | null;
  rewriteModelSyncEnvelope: (envelope: ProtocolEnvelope<SystemModelSyncPayload>) => ProtocolEnvelope<SystemModelSyncPayload>;
}

type InboundFeatureEvent = Extract<
  InboundAdapterEvent,
  | { kind: "model_sync" }
  | { kind: "motion_tuning_samples_state" }
>;

export function dispatchInboundFeatureEvent(
  deps: InboundFeatureDispatchDeps,
  event: InboundFeatureEvent,
): void {
  switch (event.kind) {
    case "model_sync":
      deps.modelSyncAdapter?.applyModelSyncMessage(
        deps.rewriteModelSyncEnvelope(event.envelope),
      );
      deps.state.statusMessage = "模型能力已同步。";
      deps.pushHistory("system", deps.state.statusMessage);
      return;
    case "motion_tuning_samples_state":
      deps.motionTuningAdapter?.applyMotionTuningSamplesState(event.envelope);
      return;
  }
}
