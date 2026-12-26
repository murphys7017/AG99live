export const DESKTOP_MEDIA_SCHEMA = "ag99live.desktop_media.v1" as const;

export type DesktopMediaPlaybackState =
  | "playing"
  | "paused"
  | "stopped"
  | "unknown";

export type DesktopMediaUnavailableReason =
  | "no_active_session"
  | "source_unavailable";

export interface DesktopMediaState {
  schema_version: typeof DESKTOP_MEDIA_SCHEMA;
  available: boolean;
  unavailable_reason: DesktopMediaUnavailableReason | null;
  state: DesktopMediaPlaybackState;
  session_id: string | null;
  track: {
    id?: string;
    title?: string;
    artist?: string;
    album?: string;
  } | null;
  position_ms: number | null;
  duration_ms: number | null;
  observed_at_epoch_ms: number;
}
