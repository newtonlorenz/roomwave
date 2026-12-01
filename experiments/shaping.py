"""Offline comparison of 24-to-16-bit requantisation at 48 kHz.

Each method receives the same synthetic PCM24 samples. The shaped conversion has
one error accumulator and one deterministic dither generator per stereo channel.
Each output is generated once; every metric uses that same output. No audio I/O.
Run python3 experiments/shaping.py [--json].
"""

import argparse
import array
import json
import math
import random

import fidelity
from quiet import fft

RATE = 48000
COUNT = 16384
TONE_BIN = 341
PCM24_SCALE = 1 << 23
PCM16_SCALE = 1 << 15
RATIO = PCM24_SCALE // PCM16_SCALE
LEVELS = (-1, -60, -84, -90, -96, -100, -108, -114, -120)


class Shaper:
    """First-order error feedback, with a lightly randomised decision threshold.

    Units of state are PCM24 codes (256 per 16-bit LSB). Randomisation reduces
    deterministic idle patterns. The previous quantisation residual is the only
    feedback tap. Around digital silence, on exact 16-bit codes and within one
    LSB of either rail, bypass shaping and clear that channel's residual.
    Shaping is strongest below 4 output LSB and tapers to zero at 16 LSB,
    including all near-rail signals. A 1.5-LSB guard bounds instantaneous
    error relative to representable input. It does not impose a spectral mask.
    The measurement reports the largest high-frequency error bin as well.
    """

    def __init__(self, seed=997):
        self.random = [random.Random(seed), random.Random(seed + 1)]
        self.residual = [0, 0]
        self.peak_guard_hits = 0

    def reset(self):
        """Begin a discontinuous segment without feeding old quantisation error into it."""
        self.residual = [0, 0]

    def convert(self, samples):
        if len(samples) % 2:
            raise ValueError("Expected complete stereo frames.")
        output = array.array("h")
        for i, source in enumerate(samples):
            channel = i % 2
            # Saturate to the range representable by the output before feedback.
            x = max(-PCM24_SCALE, min((PCM16_SCALE - 1) * RATIO, source))
            magnitude = abs(x) / RATIO
            if x % RATIO == 0 or magnitude >= 16:
                quantised = round(x / RATIO)
                self.residual[channel] = 0
            else:
                weight = min(1.0, (16 - magnitude) / 12)
                corrected = x + weight * self.residual[channel]
                rng = self.random[channel]
                # Fractional codes only: centred, +/- 0.75-LSB triangular
                # threshold. Dither is excluded from the feedback state.
                threshold = (rng.random() - rng.random()) * (RATIO * .75 * weight)
                quantised = round((corrected + threshold) / RATIO)
                # Retain feedback when peak-limiting, capped at one LSB to
                # prevent overload or an unbounded delayed correction.
                if abs(quantised * RATIO - x) > RATIO * 1.5:
                    self.peak_guard_hits += 1
                    quantised = round(x / RATIO)
                self.residual[channel] = max(-RATIO, min(RATIO, corrected - quantised * RATIO))
            output.append(quantised)
        return output


def db(amplitude):
    return round(20 * math.log10(amplitude), 3) if amplitude > 0 else None


def source_for(level):
    peak = PCM24_SCALE * 10 ** (level / 20)
    mono = array.array("i", (round(peak * math.sin(2 * math.pi * TONE_BIN * i / COUNT))
                             for i in range(COUNT)))
    return array.array("i", (v for left in mono for v in (left, 0)))


def metrics(input_codes, output, source_fft):
    mono = output[::2]
    response = fft(mono.tolist())
    n = len(mono)
    error = [y - x for x, y in zip(source_fft[:n // 2 + 1], response[:n // 2 + 1])]
    # One-sided power with DC/Nyquist counted once (Parseval). No averaging,
    # window, weighting or frequency compensation. The sine is exactly bin centred.
    power = [(1 if k in (0, n // 2) else 2) * abs(z / n) ** 2 for k, z in enumerate(error)]
    def band(lo, hi):
        return db(math.sqrt(sum(p for k, p in enumerate(power) if lo <= k * RATE / n <= hi))
                  / PCM16_SCALE)
    fundamental = abs(response[TONE_BIN])
    harmonics = math.sqrt(sum(abs(response[h * TONE_BIN]) ** 2 for h in range(2, 11)))
    high_peaks = [(1 if k == n // 2 else 2) * abs(error[k]) / (n * PCM16_SCALE)
                  for k in range(n // 3 + 1, n // 2 + 1)]
    return dict(fundamental_peak_dbfs=db(2 * fundamental / n / PCM16_SCALE),
                thd_2_to_10_dbc=db(harmonics / fundamental) if fundamental else None,
                error_20hz_to_8khz_dbfs=band(20, 8000), error_20hz_to_20khz_dbfs=band(20, 20000),
                total_error_dbfs=band(0, RATE / 2), largest_16_to_24khz_error_bin_peak_dbfs=db(max(high_peaks)),
                peak_sample_error_lsb=max(abs(y - x / RATIO) for x, y in zip(input_codes[::2], mono)))


def compare(level):
    codes = source_for(level)
    source_fft = fft([x / RATIO for x in codes[::2]])
    floats = array.array("f", (sample / PCM24_SCALE for sample in codes))
    shaped = Shaper()
    outputs = {"nearest": fidelity.production(floats), "tpdf": fidelity.dithered(floats),
               "shaped": shaped.convert(codes)}
    results = {method: metrics(codes, output, source_fft) for method, output in outputs.items()}
    results["shaped"]["peak_guard_hits"] = shaped.peak_guard_hits
    return results


def display(value):
    return "      —" if value is None else f"{value:7.2f}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    measured = {str(level): compare(level) for level in LEVELS}
    if args.json:
        print(json.dumps({"rate_hz": RATE, "sample_frames": COUNT, "tone_hz": TONE_BIN * RATE / COUNT,
                          "seed": 997, "sweep": measured}, indent=2, allow_nan=False))
        return
    print(f"{TONE_BIN * RATE / COUNT:.4f} Hz coherent sine, left channel; — means zero or undefined.")
    print(" Input   Method   Fundamental   20Hz–8k   20Hz–20k  Total RMS   THD 2–10   HF bin peak")
    print("  dBFS              dBFS pk     dBFS RMS  dBFS RMS    dBFS        dBc        dBFS")
    for level, methods in measured.items():
        for method, row in methods.items():
            values = [row[key] for key in ("fundamental_peak_dbfs", "error_20hz_to_8khz_dbfs",
                      "error_20hz_to_20khz_dbfs", "total_error_dbfs", "thd_2_to_10_dbc",
                      "largest_16_to_24khz_error_bin_peak_dbfs")]
            print(f"{level:>5}   {method:7s} " + "   ".join(display(value) for value in values))


if __name__ == "__main__":
    main()
