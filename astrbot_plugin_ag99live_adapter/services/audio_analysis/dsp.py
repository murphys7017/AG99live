"""Deterministic CPU DSP matching the current desktop speech-signal path."""

from __future__ import annotations

import math
import threading

import numpy as np

from .contracts import AudioFeatureFrame

FRAME_RATE_HZ = 30
ANALYSER_FFT_SIZE = 1024

SPEECH_ANALYSIS_BAND_MIN_HZ = 160.0
SPEECH_ANALYSIS_BAND_MAX_HZ = 4_200.0
SPEECH_EMPHASIS_BAND_MIN_HZ = 900.0
SPEECH_EMPHASIS_RATIO_FLOOR = 0.24
SPEECH_EMPHASIS_RATIO_SPAN = 0.24

SPEECH_HEAD_ENVELOPE_ATTACK_PER_SECOND = 10.0
SPEECH_HEAD_ENVELOPE_RELEASE_PER_SECOND = 3.4
SPEECH_BODY_ENVELOPE_ATTACK_PER_SECOND = 5.5
SPEECH_BODY_ENVELOPE_RELEASE_PER_SECOND = 2.4
SPEECH_HEAD_ACTIVITY_FLOOR = 0.42
SPEECH_AUDIO_GAIN_SPAN = 1.32
SPEECH_AUDIO_GAIN_MAX = 1.68
SPEECH_BODY_ACTIVITY_FLOOR = 0.34
SPEECH_BODY_GAIN_SPAN = 1.0
SPEECH_BODY_GAIN_MAX = 1.18
SPEECH_VOICED_ENTER_THRESHOLD = 0.028
SPEECH_VOICED_EXIT_THRESHOLD = 0.012
SPEECH_EMPHASIS_RISE_THRESHOLD_PER_SECOND = 1.5
SPEECH_EMPHASIS_RISE_GAIN = 0.09
SPEECH_EMPHASIS_ATTACK_PER_SECOND = 18.0
SPEECH_EMPHASIS_RELEASE_PER_SECOND = 7.0
SPEECH_EMPHASIS_MAX = 0.42
SPEECH_AUDIO_EMPHASIS_MAX = 0.22
SPEECH_HEAD_EMPHASIS_GAIN = 0.38
SPEECH_BODY_EMPHASIS_GAIN = 0.24


class SpeechSignalState:
    """State that may be shared across adjacent segments in one audio sequence."""

    __slots__ = (
        "mouth_round",
        "mouth_wide",
        "lip_sync_intensity",
        "speech_head_envelope",
        "speech_body_envelope",
        "speech_emphasis_envelope",
        "speech_voiced",
        "posture_phase",
        "posture_strength",
        "smoothed_spectrum_power",
        "_lock",
    )

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.mouth_round = 0.0
            self.mouth_wide = 0.0
            self.lip_sync_intensity = 0.0
            self.speech_head_envelope = 0.0
            self.speech_body_envelope = 0.0
            self.speech_emphasis_envelope = 0.0
            self.speech_voiced = False
            self.posture_phase = 0.0
            self.posture_strength = 0.0
            self.smoothed_spectrum_power: np.ndarray | None = None


class AudioDspProcessor:
    """Convert ordered mono samples to append-only 30 Hz speech feature frames.

    Input windows use the current WebAudio analyzer's approximately 32 ms
    duration. Audio can be supplied in arbitrary chunks; only the overlap
    needed for the next frame is retained.
    """

    def __init__(
        self,
        sample_rate: int,
        *,
        state: SpeechSignalState | None = None,
        frame_rate_hz: int = FRAME_RATE_HZ,
        fft_size_at_32khz: int = ANALYSER_FFT_SIZE,
    ) -> None:
        if type(sample_rate) is not int or not 8_000 <= sample_rate <= 192_000:
            raise ValueError("audio_dsp_sample_rate_invalid")
        if type(frame_rate_hz) is not int or not 1 <= frame_rate_hz <= 120:
            raise ValueError("audio_dsp_frame_rate_invalid")
        if type(fft_size_at_32khz) is not int or not 256 <= fft_size_at_32khz <= 8192:
            raise ValueError("audio_dsp_fft_size_invalid")

        self.sample_rate = sample_rate
        self.frame_rate_hz = frame_rate_hz
        self.window_size = max(
            256,
            round(fft_size_at_32khz * sample_rate / 32_000),
        )
        self._state = state or SpeechSignalState()
        self._window = np.blackman(self.window_size).astype(np.float64)
        self._window_sum = max(float(np.sum(self._window)), 1e-12)
        self._buffer = np.empty(0, dtype=np.float32)
        self._buffer_start = 0
        self._received_samples = 0
        self._next_frame_index = 0
        self._closed = False

    @property
    def received_samples(self) -> int:
        return self._received_samples

    def append_pcm16le(
        self,
        pcm16le: bytes,
        *,
        sample_offset: int,
        final: bool = False,
    ) -> list[AudioFeatureFrame]:
        if not isinstance(pcm16le, bytes) or len(pcm16le) % 2:
            raise ValueError("audio_dsp_pcm16le_invalid")
        if type(sample_offset) is not int or sample_offset != self._received_samples:
            raise ValueError("audio_dsp_sample_offset_invalid")
        samples = np.frombuffer(pcm16le, dtype="<i2").astype(np.float32)
        samples *= 1.0 / 32768.0
        return self.append_samples(samples, final=final)

    def append_samples(
        self,
        samples: np.ndarray,
        *,
        final: bool = False,
    ) -> list[AudioFeatureFrame]:
        with self._state._lock:
            return self._append_samples_locked(samples, final=final)

    def _append_samples_locked(
        self,
        samples: np.ndarray,
        *,
        final: bool,
    ) -> list[AudioFeatureFrame]:
        if self._closed:
            raise RuntimeError("audio_dsp_stream_closed")
        if type(final) is not bool:
            raise ValueError("audio_dsp_final_flag_invalid")
        incoming = np.asarray(samples, dtype=np.float32)
        if incoming.ndim != 1 or not np.all(np.isfinite(incoming)):
            raise ValueError("audio_dsp_samples_invalid")
        if incoming.size and (np.min(incoming) < -1.0 or np.max(incoming) > 1.0):
            raise ValueError("audio_dsp_samples_out_of_range")

        if incoming.size:
            if self._buffer.size:
                self._buffer = np.concatenate((self._buffer, incoming))
            else:
                self._buffer = incoming.copy()
                self._buffer_start = self._received_samples
            self._received_samples += int(incoming.size)

        frames: list[AudioFeatureFrame] = []
        while True:
            frame_start = self._sample_at_frame(self._next_frame_index)
            available = self._received_samples - frame_start
            if available <= 0:
                break
            if available < self.window_size and not final:
                break

            frame = np.zeros(self.window_size, dtype=np.float32)
            source_start = max(frame_start, self._buffer_start)
            copy_count = min(
                self.window_size,
                max(0, self._received_samples - source_start),
            )
            if copy_count:
                source_offset = source_start - self._buffer_start
                frame_offset = source_start - frame_start
                frame[frame_offset : frame_offset + copy_count] = self._buffer[
                    source_offset : source_offset + copy_count
                ]
            frames.append(self._analyse_frame(frame, self._next_frame_index))
            self._next_frame_index += 1

        if final:
            self._closed = True
        self._discard_before_next_frame()
        return frames

    def _sample_at_frame(self, frame_index: int) -> int:
        return round(frame_index * self.sample_rate / self.frame_rate_hz)

    def _discard_before_next_frame(self) -> None:
        next_start = min(
            self._sample_at_frame(self._next_frame_index),
            self._received_samples,
        )
        drop_count = max(0, next_start - self._buffer_start)
        if drop_count:
            self._buffer = self._buffer[drop_count:].copy()
            self._buffer_start += drop_count

    def _analyse_frame(self, frame: np.ndarray, frame_index: int) -> AudioFeatureFrame:
        dt = 1.0 / self.frame_rate_hz
        double_frame = frame.astype(np.float64)
        rms = float(np.sqrt(np.mean(double_frame * double_frame)))
        spectrum_power = self._smoothed_power_spectrum(frame)
        speech_energy = _clamp((rms - 0.008) * 5.5)
        speech_emphasis = self._resolve_emphasis(spectrum_power)

        if self._state.speech_voiced:
            self._state.speech_voiced = speech_energy > SPEECH_VOICED_EXIT_THRESHOLD
        else:
            self._state.speech_voiced = speech_energy >= SPEECH_VOICED_ENTER_THRESHOLD

        target_energy = speech_energy if self._state.speech_voiced else 0.0
        previous_head = self._state.speech_head_envelope
        self._state.speech_head_envelope = _advance_envelope(
            previous_head,
            target_energy,
            dt,
            SPEECH_HEAD_ENVELOPE_ATTACK_PER_SECOND,
            SPEECH_HEAD_ENVELOPE_RELEASE_PER_SECOND,
        )
        self._state.speech_body_envelope = _advance_envelope(
            self._state.speech_body_envelope,
            target_energy,
            dt,
            SPEECH_BODY_ENVELOPE_ATTACK_PER_SECOND,
            SPEECH_BODY_ENVELOPE_RELEASE_PER_SECOND,
        )

        head_rise = max(
            0.0,
            (self._state.speech_head_envelope - previous_head) / dt,
        )
        envelope_emphasis = _clamp(
            (head_rise - SPEECH_EMPHASIS_RISE_THRESHOLD_PER_SECOND)
            * SPEECH_EMPHASIS_RISE_GAIN,
            0.0,
            SPEECH_EMPHASIS_MAX,
        )
        emphasis_target = (
            max(
                envelope_emphasis,
                speech_emphasis * SPEECH_AUDIO_EMPHASIS_MAX,
            )
            if self._state.speech_voiced
            else 0.0
        )
        self._state.speech_emphasis_envelope = _advance_envelope(
            self._state.speech_emphasis_envelope,
            emphasis_target,
            dt,
            SPEECH_EMPHASIS_ATTACK_PER_SECOND,
            SPEECH_EMPHASIS_RELEASE_PER_SECOND,
        )

        if self._state.speech_head_envelope < 0.001:
            self._state.speech_head_envelope = 0.0
        if self._state.speech_body_envelope < 0.001:
            self._state.speech_body_envelope = 0.0
        if self._state.speech_emphasis_envelope < 0.001:
            self._state.speech_emphasis_envelope = 0.0

        if self._state.speech_voiced:
            self._state.posture_phase = (
                self._state.posture_phase
                + min(dt, 0.25)
                * (2.8 + self._state.speech_head_envelope * 2.4)
            ) % (2 * math.pi)
        self._state.posture_strength = _advance_envelope(
            self._state.posture_strength,
            (
                min(0.8, 0.46 + self._state.speech_head_envelope * 0.38)
                if self._state.speech_voiced
                else 0.0
            ),
            dt,
            9.0,
            4.0,
        )

        if rms > 0.01:
            round_value, wide_value = self._estimate_vowel_shape(frame, spectrum_power, rms)
        else:
            round_value, wide_value = 0.0, 0.0
        mouth_blend = 1.0 - math.exp(-25.0 * dt)
        strength = max(0.0, rms - 0.006)
        opening = strength / (strength + 0.065)
        shape_gain = min(1.0, strength / 0.025)
        self._state.mouth_round += (
            shape_gain * round_value - self._state.mouth_round
        ) * mouth_blend
        self._state.mouth_wide += (
            shape_gain * wide_value - self._state.mouth_wide
        ) * mouth_blend
        self._state.lip_sync_intensity += (
            opening
            * (1.0 - 0.42 * max(round_value, wide_value))
            - self._state.lip_sync_intensity
        ) * mouth_blend

        head_gain = min(
            SPEECH_AUDIO_GAIN_MAX,
            (
                SPEECH_HEAD_ACTIVITY_FLOOR
                if self._state.speech_voiced
                else 0.0
            )
            + self._state.speech_head_envelope * SPEECH_AUDIO_GAIN_SPAN
            + self._state.speech_emphasis_envelope * SPEECH_HEAD_EMPHASIS_GAIN,
        )
        body_gain = min(
            SPEECH_BODY_GAIN_MAX,
            (
                SPEECH_BODY_ACTIVITY_FLOOR
                if self._state.speech_voiced
                else 0.0
            )
            + self._state.speech_body_envelope * SPEECH_BODY_GAIN_SPAN
            + self._state.speech_emphasis_envelope * SPEECH_BODY_EMPHASIS_GAIN,
        )
        t_ms = frame_index * 1000.0 / self.frame_rate_hz
        return AudioFeatureFrame(
            frame_index=frame_index,
            t_ms=t_ms,
            voiced=self._state.speech_voiced,
            speech_energy=speech_energy,
            speech_emphasis=speech_emphasis,
            lip_sync_intensity=_clamp(self._state.lip_sync_intensity),
            mouth_round=_clamp(self._state.mouth_round),
            mouth_wide=_clamp(self._state.mouth_wide),
            speech_head_gain=head_gain / SPEECH_AUDIO_GAIN_MAX,
            speech_body_gain=body_gain / SPEECH_BODY_GAIN_MAX,
            posture_phase=self._state.posture_phase,
            posture_strength=_clamp(self._state.posture_strength),
        )

    def _smoothed_power_spectrum(self, frame: np.ndarray) -> np.ndarray:
        windowed = frame.astype(np.float64) * self._window
        magnitude = np.abs(np.fft.rfft(windowed)) * (2.0 / self._window_sum)
        current_power = np.square(magnitude[:-1])
        previous = self._state.smoothed_spectrum_power
        if previous is None or previous.shape != current_power.shape:
            smoothed = current_power
        else:
            smoothed = 0.28 * previous + 0.72 * current_power
        self._state.smoothed_spectrum_power = smoothed
        return smoothed

    def _resolve_emphasis(self, spectrum_power: np.ndarray) -> float:
        if spectrum_power.size == 0:
            return 0.0
        frequencies = np.arange(spectrum_power.size) * (
            self.sample_rate / self.window_size
        )
        decibels = 10.0 * np.log10(np.maximum(spectrum_power, 1e-20))
        normalized_bins = _clamp_array((decibels + 100.0) / 70.0)
        byte_bins = np.square(normalized_bins)

        speech_mask = (
            (frequencies >= SPEECH_ANALYSIS_BAND_MIN_HZ)
            & (frequencies <= SPEECH_ANALYSIS_BAND_MAX_HZ)
        )
        upper_mask = (
            (frequencies >= SPEECH_EMPHASIS_BAND_MIN_HZ)
            & (frequencies <= SPEECH_ANALYSIS_BAND_MAX_HZ)
        )
        speech_energy = float(np.sum(byte_bins[speech_mask]))
        if speech_energy <= 0:
            return 0.0
        upper_ratio = float(np.sum(byte_bins[upper_mask])) / speech_energy
        return _clamp(
            (upper_ratio - SPEECH_EMPHASIS_RATIO_FLOOR)
            / SPEECH_EMPHASIS_RATIO_SPAN
        )

    def _estimate_vowel_shape(
        self,
        frame: np.ndarray,
        spectrum_power: np.ndarray,
        rms: float,
    ) -> tuple[float, float]:
        byte_samples = np.clip(np.rint(frame * 128.0 + 128.0), 0, 255)
        centered = byte_samples - 128.0
        step = max(1, math.floor(self.sample_rate / 8_000))
        max_lag = min(
            math.floor(self.sample_rate / 75),
            self.window_size // 2,
        )
        periodicity = 0.0
        for lag in range(math.floor(self.sample_rate / 500), max_lag + 1, step):
            current = centered[lag::step]
            delayed = centered[:-lag:step]
            count = min(current.size, delayed.size)
            if count == 0:
                continue
            current = current[:count]
            delayed = delayed[:count]
            denominator = math.sqrt(
                float(np.dot(current, current) * np.dot(delayed, delayed))
                + 1e-12
            )
            periodicity = max(
                periodicity,
                float(np.dot(current, delayed)) / denominator,
            )

        confidence = _clamp((periodicity - 0.55) / 0.3)
        bin_width_hz = self.sample_rate / self.window_size
        frequencies = np.arange(spectrum_power.size) * bin_width_hz
        band_mask = (frequencies >= 300.0) & (frequencies <= 3_300.0)
        weighted_power = spectrum_power * np.square(frequencies / 1_000.0)
        total = float(np.sum(weighted_power[band_mask]))
        low = float(
            np.sum(weighted_power[band_mask & (frequencies < 1_000.0)])
        )
        high = float(
            np.sum(weighted_power[band_mask & (frequencies >= 1_850.0)])
        )
        return (
            confidence * _clamp((low / (total + 1e-12) - 0.72) * 3.5),
            confidence * _clamp((high / (total + 1e-12) - 0.18) * 3.0),
        )


def _advance_envelope(
    current: float,
    target: float,
    delta_time_seconds: float,
    attack_per_second: float,
    release_per_second: float,
) -> float:
    rate = attack_per_second if target > current else release_per_second
    blend = 1.0 - math.exp(-max(0.0, delta_time_seconds) * rate)
    return current + (target - current) * blend


def _clamp(value: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    return max(minimum, min(maximum, value))


def _clamp_array(values: np.ndarray) -> np.ndarray:
    return np.clip(values, 0.0, 1.0)
