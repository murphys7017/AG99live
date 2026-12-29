import { SCHEMA_BODY_MOTION_TRACK_V1 } from "./protocolSchema.generated.js";

export { SCHEMA_BODY_MOTION_TRACK_V1 };

export interface BodyMotionTrackChannel {
  axis_id: string;
  parameter_id: string;
  weight: number;
  values: number[];
}

export interface BodyMotionTrack {
  schema_version: typeof SCHEMA_BODY_MOTION_TRACK_V1;
  model_id: string;
  profile_id: string;
  profile_revision: number;
  profile_source_hash: string;
  source_schema: "ardy.motion_chunk.v1";
  source_start_frame: number;
  fps: 20;
  frame_count: 40;
  channels: BodyMotionTrackChannel[];
}

export interface BodyMotionPreviewPayload {
  expires_at_epoch_ms: number;
  track: BodyMotionTrack;
}

export interface BodyMotionPlaybackTrack {
  track_id: string;
  fps: number;
  frame_count: number;
  channels: BodyMotionTrackChannel[];
  playbackClockReader?: {
    getElapsedMs(): number | null;
  };
  onComplete?: () => void;
}

export interface BodyMotionPlayer {
  canStartBodyMotionTrack(track: BodyMotionPlaybackTrack): boolean;
  startBodyMotionTrack(track: BodyMotionPlaybackTrack): boolean;
  cancelBodyMotionTrack(trackId?: string): void;
  releaseBodyMotionTrack(trackId?: string): void;
  getBodyMotionTrackError(): string;
}
