/** Bounded downlink PCM frame decoder; uplink microphone frames use type 1. */
import { incrementalIdentityString } from "./incrementalOutputProtocol.js";
import { INCREMENTAL_OUTPUT_SCHEMA_VERSION } from "../../types/protocolSchema.generated.js";
import {
  BINARY_FRAME_HEADER_BYTES,
  BINARY_FRAME_MAX_METADATA_BYTES,
  BINARY_FRAME_TYPE_OUTPUT_AUDIO,
  parseBinaryFrame,
} from "../runtime/binaryFrame.js";

export interface OutputAudioFrameMetadata {
  schema_version: typeof INCREMENTAL_OUTPUT_SCHEMA_VERSION;
  turn_id: string;
  core_turn_id: string;
  persona_result_id: string;
  segment_message_id: string;
  stream_id: string;
  segment_index: number;
  seq: number;
  sample_offset: number;
  encoding: "pcm16le";
  sample_rate: 32000;
  channels: 1;
}

export interface OutputAudioFrame {
  metadata: OutputAudioFrameMetadata;
  pcm: Uint8Array;
}

const MAX_PCM_BYTES = 64 * 1024;


function sequence(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new Error(`output_audio_sequence_invalid:${field}`);
  }
  return value;
}

export function parseOutputAudioFrame(buffer: ArrayBuffer): OutputAudioFrame {
  if (
    buffer.byteLength
    > BINARY_FRAME_HEADER_BYTES + BINARY_FRAME_MAX_METADATA_BYTES + MAX_PCM_BYTES
  ) {
    throw new Error("output_audio_frame_size_invalid");
  }
  const frame = parseBinaryFrame(buffer);
  if (frame.frameType !== BINARY_FRAME_TYPE_OUTPUT_AUDIO || frame.flags !== 0) {
    throw new Error("output_audio_frame_header_invalid");
  }
  const value = frame.metadata;
  if (value.schema_version !== INCREMENTAL_OUTPUT_SCHEMA_VERSION
    || value.encoding !== "pcm16le" || value.sample_rate !== 32000
    || value.channels !== 1) {
    throw new Error("output_audio_format_invalid");
  }
  const pcm = frame.payload;
  if (!pcm.length || pcm.length > MAX_PCM_BYTES || pcm.length % 2 !== 0) {
    throw new Error("output_audio_pcm_invalid");
  }
  const seq = sequence(value.seq, "seq");
  const sampleOffset = sequence(value.sample_offset, "sample_offset");
  if (seq === 0 || !Number.isSafeInteger(sampleOffset + pcm.length / 2)) {
    throw new Error("output_audio_sample_range_invalid");
  }
  return {
    metadata: {
      schema_version: INCREMENTAL_OUTPUT_SCHEMA_VERSION,
      turn_id: incrementalIdentityString(value.turn_id, "turn_id"),
      core_turn_id: incrementalIdentityString(value.core_turn_id, "core_turn_id"),
      persona_result_id: incrementalIdentityString(value.persona_result_id, "persona_result_id"),
      segment_message_id: incrementalIdentityString(value.segment_message_id, "segment_message_id"),
      stream_id: incrementalIdentityString(value.stream_id, "stream_id"),
      segment_index: sequence(value.segment_index, "segment_index"),
      seq,
      sample_offset: sampleOffset,
      encoding: "pcm16le",
      sample_rate: 32000,
      channels: 1,
    },
    pcm,
  };
}
