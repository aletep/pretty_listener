from __future__ import annotations

import math

EMBEDDING_MODEL = "local_mfcc_pitch"
EMBEDDING_VERSION = "2"
VOICEPRINT_SIMILARITY_THRESHOLD = 0.965
VOICEPRINT_MATCH_MARGIN = 0.025
MIN_ACTIVE_SPEECH_SECONDS = 0.8


def extract_voiceprint(
    pcm_bytes: bytes,
    sample_rate: int,
    sample_width_bytes: int = 2,
) -> list[float] | None:
    if sample_width_bytes != 2 or not pcm_bytes:
        return None

    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("Missing dependency 'numpy'. Install project dependencies.") from exc

    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
    if samples.size < int(sample_rate * MIN_ACTIVE_SPEECH_SECONDS):
        return None

    samples = samples / 32768.0
    samples = samples - float(np.mean(samples))
    if float(np.sqrt(np.mean(samples * samples))) < 0.002:
        return None

    frame_size = max(256, int(round(sample_rate * 0.025)))
    hop = max(80, int(round(sample_rate * 0.010)))
    if samples.size < frame_size:
        return None

    frames = _frame_audio(np, samples, frame_size, hop)
    frame_rms = np.sqrt(np.mean(frames * frames, axis=1))
    peak_rms = float(np.percentile(frame_rms, 95))
    floor_rms = float(np.percentile(frame_rms, 30))
    active_threshold = max(0.006, min(floor_rms * 1.8, peak_rms * 0.35))
    active_mask = frame_rms >= active_threshold
    if int(np.count_nonzero(active_mask)) * hop / sample_rate < MIN_ACTIVE_SPEECH_SECONDS:
        return None

    active_frames = frames[active_mask]
    window = np.hanning(frame_size).astype(np.float32)
    emphasized = samples.copy()
    emphasized[1:] = emphasized[1:] - 0.97 * emphasized[:-1]
    emphasized_frames = _frame_audio(np, emphasized, frame_size, hop)[active_mask]

    n_fft = 1 << (frame_size - 1).bit_length()
    power = np.abs(np.fft.rfft(emphasized_frames * window, n=n_fft, axis=1)) ** 2
    power = power + 1e-10
    frequencies = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    total_power = power.sum(axis=1)

    features: list[float] = []

    filterbank = _mel_filterbank(np, sample_rate, n_fft, band_count=30)
    mel_energy = np.maximum(power @ filterbank.T, 1e-10)
    log_mel = np.log(mel_energy)
    mfcc = _dct(np, log_mel, coefficient_count=14)[:, 1:14]
    features.extend((np.mean(mfcc, axis=0) / 20.0).tolist())
    features.extend((np.std(mfcc, axis=0) / 10.0).tolist())
    if mfcc.shape[0] > 1:
        delta = np.diff(mfcc, axis=0)
        features.extend((np.std(delta, axis=0) / 10.0).tolist())
    else:
        features.extend([0.0] * mfcc.shape[1])

    centroid = (power * frequencies.reshape(1, -1)).sum(axis=1) / total_power
    bandwidth = np.sqrt(
        ((frequencies.reshape(1, -1) - centroid.reshape(-1, 1)) ** 2 * power).sum(axis=1)
        / total_power
    )
    cumulative = np.cumsum(power, axis=1)
    rolloff_indices = np.argmax(cumulative >= total_power.reshape(-1, 1) * 0.85, axis=1)
    rolloff = frequencies[rolloff_indices]
    flatness = np.exp(np.mean(np.log(power), axis=1)) / np.mean(power, axis=1)
    for values in (centroid, bandwidth, rolloff):
        mean, std = _mean_std(values / sample_rate)
        features.extend([mean, std])
    mean, std = _mean_std(flatness)
    features.extend([mean, std])

    voice_bands = [
        (80, 250),
        (250, 500),
        (500, 1000),
        (1000, 2000),
        (2000, 3500),
        (3500, min(7600, sample_rate / 2)),
    ]
    for low, high in voice_bands:
        mask = (frequencies >= low) & (frequencies < high)
        if not np.any(mask):
            features.extend([0.0, 0.0])
            continue
        ratio = power[:, mask].sum(axis=1) / total_power
        log_ratio = np.log(np.maximum(ratio, 1e-6)) / 6.0
        mean, std = _mean_std(log_ratio)
        features.extend([mean, std])

    pitch_values, pitch_strengths = _estimate_pitch(np, active_frames, sample_rate, window)
    if pitch_values:
        pitch_array = np.asarray(pitch_values, dtype=np.float32)
        strength_array = np.asarray(pitch_strengths, dtype=np.float32)
        features.append(float(len(pitch_values) / active_frames.shape[0]))
        features.append(float(math.log2(max(1.0, float(np.median(pitch_array))) / 180.0)))
        features.append(float(np.std(pitch_array) / max(1.0, float(np.mean(pitch_array)))))
        mean, std = _mean_std(strength_array)
        features.extend([mean, std])
    else:
        features.extend([0.0, 0.0, 0.0, 0.0, 0.0])

    vector = np.asarray(features, dtype=np.float32)
    vector = np.nan_to_num(vector, nan=0.0, posinf=0.0, neginf=0.0)
    vector = vector - float(np.mean(vector))
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm) or norm <= 1e-8:
        return None
    vector = vector / norm
    return [round(float(value), 6) for value in vector]


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return -1.0
    numerator = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm <= 0.0 or right_norm <= 0.0:
        return -1.0
    return numerator / (left_norm * right_norm)


def _frame_audio(np, samples, frame_size: int, hop: int):
    frame_count = 1 + max(0, (samples.size - frame_size) // hop)
    return np.stack(
        [samples[index * hop : index * hop + frame_size] for index in range(frame_count)]
    )


def _mel_filterbank(np, sample_rate: int, n_fft: int, band_count: int):
    min_hz = 70.0
    max_hz = min(7600.0, sample_rate / 2.0 - 1.0)
    mel_points = np.linspace(
        _hz_to_mel(min_hz),
        _hz_to_mel(max_hz),
        band_count + 2,
    )
    hz_points = np.asarray([_mel_to_hz(float(mel)) for mel in mel_points])
    bins = np.floor((n_fft + 1) * hz_points / sample_rate).astype(int)
    bins = np.clip(bins, 0, n_fft // 2)

    filters = np.zeros((band_count, n_fft // 2 + 1), dtype=np.float32)
    for index in range(1, band_count + 1):
        left = int(bins[index - 1])
        center = int(bins[index])
        right = int(bins[index + 1])
        if center <= left:
            center = left + 1
        if right <= center:
            right = center + 1
        right = min(right, filters.shape[1] - 1)
        center = min(center, right - 1)
        if center <= left or right <= center:
            continue
        filters[index - 1, left:center] = np.linspace(0.0, 1.0, center - left)
        filters[index - 1, center:right] = np.linspace(1.0, 0.0, right - center)
    return filters


def _dct(np, values, coefficient_count: int):
    band_count = values.shape[1]
    bands = np.arange(band_count, dtype=np.float32)
    coefficients = np.arange(coefficient_count, dtype=np.float32).reshape(-1, 1)
    basis = np.cos((math.pi / band_count) * (bands + 0.5) * coefficients)
    return values @ basis.T


def _estimate_pitch(np, frames, sample_rate: int, window) -> tuple[list[float], list[float]]:
    lag_min = max(1, int(sample_rate / 350))
    lag_max = min(frames.shape[1] - 1, int(sample_rate / 70))
    if lag_max <= lag_min:
        return [], []

    pitches: list[float] = []
    strengths: list[float] = []
    for frame in frames:
        centered = (frame - float(np.mean(frame))) * window
        energy = float(np.dot(centered, centered))
        if energy <= 1e-8:
            continue
        correlation = np.correlate(centered, centered, mode="full")[centered.size - 1 :]
        segment = correlation[lag_min : lag_max + 1]
        if segment.size == 0:
            continue
        peak_offset = int(np.argmax(segment))
        strength = float(segment[peak_offset] / (correlation[0] + 1e-8))
        if strength < 0.25:
            continue
        lag = lag_min + peak_offset
        pitches.append(float(sample_rate / lag))
        strengths.append(strength)
    return pitches, strengths


def _mean_std(values) -> tuple[float, float]:
    return float(values.mean()), float(values.std())


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * math.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)
