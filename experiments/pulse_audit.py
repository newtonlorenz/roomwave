#!/usr/bin/env python3
"""Source-only onset audit. All waveforms are generated in memory.

Compare the meter's first passing 10 ms window with a separate 1373 Hz
amplitude-envelope measurement which can see before that trigger. The latter
uses a bounded search region with known off-tone guards, as in a synthetic
fixture. It cannot reconstruct an envelope from an archived onset timestamp.
"""
import argparse
import cmath
import json
import math
from pathlib import Path
import statistics

RATE = 48000
TONE = 1373
DURATION_MS = 100


def signal(case, phase_ms=0, rate=RATE):
    start = (118 + phase_ms) / 1000
    values = []
    for i in range(round(0.42 * rate)):
        t = i / rate
        age = t - start - (0.080 if case == "receiver_delay" else 0)
        envelope = max(0.0, min(1.0, age / .005, (.1 - age) / .005))
        if case == "missing_front" and age < .080:
            envelope = 0.0
        if case == "interior_gap" and .035 <= age < .065:
            envelope = 0.0
        other = .2 if case == "off_tone_mask" and 0 <= age < .080 else .0001
        value = .05 * envelope * math.sin(2 * math.pi * TONE * t)
        value += other * math.sin(2 * math.pi * 2347 * t)
        if case == "ambiguous_background":
            value += .2 * math.sin(2 * math.pi * TONE * t)
        values.append(value)
    return values


def first_crossing(samples, rate, callback=1024):
    """Match the meter's per-callback rectangular window and first-pulse gate."""
    width = int(rate * .010)
    basis = [cmath.rect(1, -2 * math.pi * TONE * i / rate) for i in range(width)]
    for base in range(0, len(samples), callback):
        for start in range(base, min(base + callback, len(samples)) - width + 1, width):
            window = samples[start:start + width]
            energy = sum(x*x for x in window)
            projection = sum(x*w for x, w in zip(window, basis))
            score = abs(projection)**2 / (width * energy + 1e-14)
            if energy > width * 0.00015**2 and score > .27:
                return round(1000 * start / rate, 2)
    return None


def envelope(samples, rate):
    """Estimate first/last and gaps from Hann-windowed coherent tone amplitude.

    Centres are 2 ms apart and have 12 ms support. Require two consecutive
    positive windows. The first/last 70 ms must be off-tone guards in the
    fixture. A strong indistinguishable background is explicitly unscorable.
    """
    width = round(.012 * rate)
    hop = round(.002 * rate)
    taps = [(0.5 - 0.5 * math.cos(2 * math.pi * i / (width - 1))) *
            cmath.rect(1, -2 * math.pi * TONE * i / rate) for i in range(width)]
    amplitudes, centres = [], []
    for start in range(0, len(samples) - width + 1, hop):
        centres.append(1000 * (start + width / 2) / rate)
        amplitudes.append(abs(sum(a*b for a, b in zip(samples[start:start + width], taps))))
    if not amplitudes:
        return {"assessment": "insufficient_coverage"}
    duration = 1000 * len(samples) / rate
    guard = [a for t, a in zip(centres, amplitudes) if t < 70 or t > duration - 70]
    if not guard or max(amplitudes) <= 5 * max(max(guard), 1e-10):
        return {"assessment": "not_separable_from_background"}
    threshold = max(3 * max(guard), .2 * max(amplitudes))
    groups = []
    for i, amplitude in enumerate(amplitudes):
        if amplitude >= threshold:
            if groups and groups[-1][-1] == i - 1:
                groups[-1].append(i)
            else:
                groups.append([i])
    groups = [g for g in groups if len(g) >= 2]
    if not groups:
        return {"assessment": "no_sustained_tone"}
    first = centres[groups[0][0]]
    last = centres[groups[-1][-1]]
    hop_ms = 1000 * hop / rate
    gaps = [centres[b[0]] - centres[a[-1]] - hop_ms for a, b in zip(groups, groups[1:])]
    span = last - first + hop_ms
    return {"assessment": "interior_gap" if any(g >= 10 for g in gaps) else
            ("short_span" if span < .8 * DURATION_MS else "full_span"),
            "edge_start_ms": round(first, 2), "edge_end_ms": round(last + hop_ms, 2),
            "span_ms": round(span, 2), "max_internal_gap_ms": round(max(gaps, default=0), 2)}


def ordinal_audit(row):
    """Show conditional chronological pairing only when all three clocks are complete."""
    timeline = row.get("timeline", {})
    series = [timeline.get(key, []) for key in ("capture_ms", "write_ms", "microphone_ms")]
    if not row.get("expected") or any(len(seq) != row["expected"] for seq in series):
        raise ValueError("Complete capture, wire and microphone timestamp lists are required")
    if any(not all(math.isfinite(x) for x in seq) or any(b <= a for a, b in zip(seq, seq[1:]))
           for seq in series):
        raise ValueError("Non-finite or unordered stage timestamps")
    values = []
    for i, (capture, write, mic) in enumerate(zip(*series), 1):
        values.append({"pulse": i, "capture_to_write_ms": round(write - capture, 2),
                       "write_to_marker_ms": round(mic - write, 2),
                       "capture_to_marker_ms": round(mic - capture, 2)})
    return {"pairing": "ordinal_only", "median_ms": statistics.median(v["capture_to_marker_ms"] for v in values),
            "pulse_quality": row.get("pulse_quality"), "pulses": values}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="optionally audit one local JSONL run; no audio input")
    parser.add_argument("--line", type=int, default=1, help="one-based JSONL run number")
    args = parser.parse_args()
    if args.archive:
        lines = args.archive.read_text().splitlines()
        if not 1 <= args.line <= len(lines):
            parser.error("JSONL line outside the file")
        print(json.dumps(ordinal_audit(json.loads(lines[args.line - 1])), indent=2))
    else:
        for case in ("clean", "receiver_delay", "off_tone_mask", "missing_front", "interior_gap", "ambiguous_background"):
            samples = signal(case)
            print(json.dumps({"case": case, "meter_first_ms": first_crossing(samples, RATE),
                              **envelope(samples, RATE)}))
