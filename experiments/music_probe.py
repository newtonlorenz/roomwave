"""Deterministic stereo music-like fixture and feature-only acoustic gap analysis."""

import cmath
import functools
import math
import random
import statistics

from programme_bed import RATE, SCALE, SILENT_FRAMES

# Three chord voices occupy separate registers. The 200 ms steps and 200 Hz
# tuning give every rendered step an exact number of periods.
CARRIERS = (400, 800, 2400)
STEP_MS = 200
VOICE_GAINS = (.065, .05, .035)
# Calibrated against the standard phrase peak in PCM24 codes. Keep the
# louder music-only peak within the existing timing pip amplitude.
STRONG_MUSIC_GAIN = (8500 * 256 - 2) / 1004098
LEVELS = (.25, .55, 1.0)
_rng = random.Random(73041)
SCORE = tuple(tuple(_rng.choice(LEVELS) for _ in CARRIERS) for _ in range(64))


def levels_at(ms):
    step = math.floor(ms / STEP_MS)
    t = ms % STEP_MS
    crossfade = min(1.0, t / 12)
    prev, now = SCORE[(step - 1) % len(SCORE)], SCORE[step % len(SCORE)]
    # A soft attack and long release give the low and high voices a rhythmic
    # pulse without using silence as a timing marker.
    sustain = .65 + .35 * math.exp(-t / 70)
    return tuple((a + (b - a) * crossfade) * sustain for a, b in zip(prev, now))


@functools.lru_cache(maxsize=2)
def _phrase(stronger=False):
    """Render a bounded 12.8 s phrase once, including actual PCM24 low bits."""
    frames = RATE * STEP_MS // 1000
    phase = [math.tau * i / RATE for i in range(frames)]
    # Each voice has a fundamental shared across the stereo pair and distinct
    # harmonic content and panning. Reserve the frequency region of the pip.
    voice_gains = tuple(g * STRONG_MUSIC_GAIN for g in VOICE_GAINS) if stronger else VOICE_GAINS
    waves = []
    for side in range(2):
        voices = []
        for band, (freq, gain, harmonic) in enumerate(zip(CARRIERS, voice_gains, (200, 3200, 4800))):
            pan = (1, .7, .85)[band] if side == 0 else (.7, 1, .85)[band]
            voices.append([gain * pan * (math.sin(freq * t) + .25 * math.sin(harmonic * t + side * .3))
                           for t in phase])
        waves.append(voices)
    data = bytearray()
    # Envelopes change slowly. Interpolate the per-millisecond control points
    # to retain smooth, repeatable levels while keeping long trials cheap.
    for ms in range(len(SCORE) * STEP_MS):
        a, b = levels_at(ms), levels_at(ms + 1)
        frames_per_ms = RATE // 1000
        gains = list(a)
        increments = [(end - start) / frames_per_ms for start, end in zip(a, b)]
        first = ms % STEP_MS * frames_per_ms
        for i in range(first, first + frames_per_ms):
            for voices in waves:
                sample = sum(g * voice[i] for g, voice in zip(gains, voices))
                data.extend(round(sample * SCALE).to_bytes(3, "little", signed=True))
            for j in range(3):
                gains[j] += increments[j]
    return bytes(data)


def make_music(frames, stronger=False):
    data = bytearray(frames * 6)
    start = SILENT_FRAMES * 6
    if len(data) > start:
        phrase = _phrase(stronger)
        for offset in range(start, len(data), len(phrase)):
            count = min(len(phrase), len(data) - offset)
            data[offset:offset + count] = phrase[:count]
    return data


@functools.lru_cache(maxsize=4)
def _pip_basis(n):
    return [cmath.rect(1, -math.tau * 1373 * i / RATE) for i in range(n)]


def contains_pip(samples):
    """Find the loud calibration pip within one 5 or 10 ms source block."""
    if not samples:
        return False
    projection = sum(x * w for x, w in zip(samples, _pip_basis(len(samples))))
    return 2 * abs(projection) / len(samples) > .085


def _correlation(model, measured):
    model_mean, measured_mean = statistics.mean(model), statistics.mean(measured)
    a = [value - model_mean for value in model]
    b = [value - measured_mean for value in measured]
    norm = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
    return sum(x*y for x, y in zip(a, b)) / norm if norm else 0


def assess(windows, onsets, heard_ms):
    """Compare three 5 ms microphone magnitudes with the known inter-pip score.

    Calibrate each band to the room's own median gain. Require the varying
    level pattern to track in every band before looking for broadband dips.
    Silent, uncorrelated or missing input cannot establish continuous sound.
    """
    def unknown(reason):
        return {"assessment": "unverified", "reason": reason}

    if len(onsets) < 3 or len(onsets) != len(heard_ms):
        return unknown("incomplete_marker_alignment")
    starts = [h - s * 1000 for s, h in zip(onsets, heard_ms)]
    if max(starts) - min(starts) > 40:
        return unknown("inconsistent_marker_alignment")
    origin = statistics.median(starts)
    lower, upper = heard_ms[0], heard_ms[-1]
    ordered = [(t, bands) for t, bands in windows if lower <= t <= upper]
    if (len(ordered) < 100 or ordered[0][0] > lower + 6 or ordered[-1][0] < upper - 6
            or any(not 4 <= b[0] - a[0] <= 6 for a, b in zip(ordered, ordered[1:]))):
        return unknown("insufficient_microphone_coverage")
    # Leave guards around each 100 ms tone for both detector uncertainty and
    # room reflections. Report the duration actually assessed.
    rows = [(t, v) for t, v in ordered if not any(-30 <= t - h <= 170 for h in heard_ms)]
    if len(rows) < 100:
        return unknown("too_little_inter_marker_music")
    # Estimate the offset only within the tolerance of the independent tone
    # landmarks. Downsampling for this calibration bounds the work on long runs.
    sample = rows[::max(1, len(rows) // 500)]
    lead_ms = SILENT_FRAMES * 1000 / RATE
    def expected(t, shift):
        return levels_at(t - origin - lead_ms - shift)

    def correlations(shift):
        model = [expected(t, shift) for t, _ in sample]
        return [_correlation([m[j] for m in model], [v[j] for _, v in sample]) for j in range(3)]

    shift, fits = max(((i, correlations(i)) for i in range(-20, 21, 2)), key=lambda trial: min(trial[1]))
    if min(fits) < .7:
        return unknown("music_pattern_not_resolved")
    reference = [expected(t, shift) for t, _ in rows]
    gains = [statistics.median(v[j] / m[j] for (_, v), m in zip(rows, reference)) for j in range(3)]
    if min(gains) < .00015:
        return unknown("music_below_meter_floor")
    lengths = []
    count = 0
    previous = None
    for (t, v), model in zip(rows, reference):
        # A deep dip in every monitored register for at least two consecutive
        # 5 ms windows. Reverb, ambient sound and single-channel faults can mask it.
        weak = all(v[j] < .25 * gains[j] * model[j] for j in range(3))
        if count and (not weak or t - previous > 6):
            lengths.append(count)
            count = 0
        count += int(weak)
        previous = t
    if count:
        lengths.append(count)
    events = [n for n in lengths if n >= 2]
    return {"assessment": "deep_dips_detected" if events else "no_deep_dips_detected",
            "observed_ms": 5 * len(rows), "deep_dips": len(events),
            "longest_dip_ms": 5 * max(events, default=0), "min_band_correlation": round(min(fits), 3)}
