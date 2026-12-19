import {
  BINARY_FRAME_TYPE_INPUT_AUDIO,
  buildBinaryFrame,
} from "./binaryFrame.js";

export interface AudioStreamFrameMetadata {
  stream_id: string;
  turn_id: string;
  seq: number;
  encoding: "pcm16le";
  sample_rate: number;
  channels: 1;
  capture_mode?: "manual" | "ptt" | "auto";
}

export function buildAudioStreamChunkFrame(
  metadata: AudioStreamFrameMetadata,
  payload: ArrayBuffer,
): ArrayBuffer {
  return buildBinaryFrame(BINARY_FRAME_TYPE_INPUT_AUDIO, metadata, payload);
}

export function float32ToPcm16le(input: Float32Array): ArrayBuffer {
  const output = new ArrayBuffer(input.length * Int16Array.BYTES_PER_ELEMENT);
  const view = new DataView(output);
  for (let index = 0; index < input.length; index += 1) {
    const sample = Math.max(-1, Math.min(1, input[index] ?? 0));
    const scaled = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
    view.setInt16(index * Int16Array.BYTES_PER_ELEMENT, Math.round(scaled), true);
  }
  return output;
}
