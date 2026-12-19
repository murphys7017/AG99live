const MAGIC = [0x41, 0x47, 0x39, 0x39] as const;
export const BINARY_FRAME_VERSION = 1;
export const BINARY_FRAME_TYPE_INPUT_AUDIO = 1;
export const BINARY_FRAME_TYPE_OUTPUT_AUDIO = 2;
export const BINARY_FRAME_TYPE_DESKTOP_IMAGE = 3;
export const BINARY_FRAME_FLAG_FINAL_CHUNK = 1;
export const BINARY_FRAME_HEADER_BYTES = 12;
export const BINARY_FRAME_MAX_METADATA_BYTES = 64 * 1024;

export interface BinaryFrame {
  frameType: number;
  flags: number;
  metadata: Record<string, unknown>;
  payload: Uint8Array;
}

export function buildBinaryFrame(
  frameType: number,
  metadata: object,
  payload: ArrayBuffer | Uint8Array,
  flags = 0,
): ArrayBuffer {
  if (!Number.isInteger(frameType) || frameType < 1 || frameType > 255
    || !Number.isInteger(flags) || flags < 0 || flags > 0xffff) {
    throw new Error("binary_frame_header_invalid");
  }
  const encodedMetadata = JSON.stringify(metadata);
  if (typeof encodedMetadata !== "string") {
    throw new Error("binary_frame_metadata_invalid");
  }
  const metadataBytes = new TextEncoder().encode(encodedMetadata);
  if (!metadataBytes.byteLength || metadataBytes.byteLength > BINARY_FRAME_MAX_METADATA_BYTES) {
    throw new Error("binary_frame_metadata_size_invalid");
  }
  const payloadBytes = payload instanceof Uint8Array ? payload : new Uint8Array(payload);
  const frame = new ArrayBuffer(
    BINARY_FRAME_HEADER_BYTES + metadataBytes.byteLength + payloadBytes.byteLength,
  );
  const bytes = new Uint8Array(frame);
  const view = new DataView(frame);
  bytes.set(MAGIC);
  view.setUint8(4, BINARY_FRAME_VERSION);
  view.setUint8(5, frameType);
  view.setUint16(6, flags, true);
  view.setUint32(8, metadataBytes.byteLength, true);
  bytes.set(metadataBytes, BINARY_FRAME_HEADER_BYTES);
  bytes.set(payloadBytes, BINARY_FRAME_HEADER_BYTES + metadataBytes.byteLength);
  return frame;
}

export function parseBinaryFrame(buffer: ArrayBuffer): BinaryFrame {
  if (buffer.byteLength < BINARY_FRAME_HEADER_BYTES) {
    throw new Error("binary_frame_too_short");
  }
  const bytes = new Uint8Array(buffer);
  const view = new DataView(buffer);
  if (MAGIC.some((byte, index) => bytes[index] !== byte)
    || view.getUint8(4) !== BINARY_FRAME_VERSION) {
    throw new Error("binary_frame_header_invalid");
  }
  const metadataLength = view.getUint32(8, true);
  if (!metadataLength || metadataLength > BINARY_FRAME_MAX_METADATA_BYTES
    || BINARY_FRAME_HEADER_BYTES + metadataLength > buffer.byteLength) {
    throw new Error("binary_frame_metadata_size_invalid");
  }
  const raw: unknown = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(
    bytes.subarray(BINARY_FRAME_HEADER_BYTES, BINARY_FRAME_HEADER_BYTES + metadataLength),
  ));
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
    throw new Error("binary_frame_metadata_invalid");
  }
  return {
    frameType: view.getUint8(5),
    flags: view.getUint16(6, true),
    metadata: raw as Record<string, unknown>,
    payload: bytes.subarray(BINARY_FRAME_HEADER_BYTES + metadataLength),
  };
}
