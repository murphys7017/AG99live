import { captureRealtimeDesktopScreenshot } from "./desktopCapture.js";
import {
  BINARY_FRAME_FLAG_FINAL_CHUNK,
  BINARY_FRAME_TYPE_DESKTOP_IMAGE,
  buildBinaryFrame,
} from "../runtime/binaryFrame.js";

export const DESKTOP_OBSERVATION_SCHEMA = "ag99live.desktop_observation.v2" as const;
export const DESKTOP_IMAGE_CHUNK_BYTES = 32 * 1024;
export const DESKTOP_IMAGE_MAX_BYTES = 750_000;
const MAX_SOCKET_BUFFERED_BYTES = DESKTOP_IMAGE_CHUNK_BYTES;
const IMAGE_SEND_TIMEOUT_MS = 10_000;

export async function captureObservationFrame(): Promise<
  { ok: true; data: Uint8Array; mime_type: "image/jpeg" } | { ok: false; error: string }
> {
  const image = await captureRealtimeDesktopScreenshot("observation");
  if (!image) return { ok: false, error: "desktop_capture_unavailable" };
  if (!(image.data instanceof Uint8Array)
    || image.data.byteLength < 3
    || image.data.byteLength > DESKTOP_IMAGE_MAX_BYTES) {
    return { ok: false, error: "desktop_capture_size_invalid" };
  }
  if (image.data[0] !== 0xff || image.data[1] !== 0xd8 || image.data[2] !== 0xff) {
    return { ok: false, error: "desktop_capture_jpeg_invalid" };
  }
  return { ok: true, data: image.data, mime_type: "image/jpeg" };
}

export async function sendObservationImage(
  requestId: string,
  image: Uint8Array,
  socket: WebSocket,
  sendBinary: (frame: ArrayBuffer) => boolean,
): Promise<boolean> {
  if (image.byteLength < 3 || image.byteLength > DESKTOP_IMAGE_MAX_BYTES) return false;
  const deadline = Date.now() + IMAGE_SEND_TIMEOUT_MS;
  for (let offset = 0, seq = 0; offset < image.byteLength; seq += 1) {
    while (socket.readyState === WebSocket.OPEN
      && socket.bufferedAmount > MAX_SOCKET_BUFFERED_BYTES) {
      if (Date.now() >= deadline) return false;
      await new Promise((resolve) => setTimeout(resolve, 4));
    }
    if (socket.readyState !== WebSocket.OPEN || Date.now() >= deadline) return false;
    const end = Math.min(offset + DESKTOP_IMAGE_CHUNK_BYTES, image.byteLength);
    const final = end === image.byteLength;
    const metadata: Record<string, unknown> = {
      schema_version: DESKTOP_OBSERVATION_SCHEMA,
      request_id: requestId,
      seq,
    };
    if (seq === 0) metadata.total_bytes = image.byteLength;
    const frame = buildBinaryFrame(
      BINARY_FRAME_TYPE_DESKTOP_IMAGE,
      metadata,
      image.subarray(offset, end),
      final ? BINARY_FRAME_FLAG_FINAL_CHUNK : 0,
    );
    if (!sendBinary(frame)) return false;
    offset = end;
    // Let microphone capture enqueue its PCM frame between bounded image chunks.
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  return true;
}
