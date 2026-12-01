#!/usr/bin/env python3
"""Compare 48 kHz float32 to signed 16-bit conversions entirely in memory.

Run with python3 experiments/fidelity.py (or --json for machine-readable results).
The 997 Hz sine completes an integer number of cycles in one second. Sine levels
are peak dBFS. Error and silence levels are RMS relative to 32768 sample units.
THD sums the power of harmonics 2 through 10, referred to the extracted fundamental.
The harmonic bins also contain noise, including any dither. This is a conversion
measurement, with no microphone, capture, network or speaker involved.
"""

import argparse
import array
import json
import math
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge

FREQUENCY = 997
RATE = bridge.RATE
SCALE = 32768
SEED = 997


def production(samples):
    return array.array("h", bridge.pcm16(samples.tobytes()))


def baseline(samples):
    """The validated prototype scaled by 32767, rounded to float32, then nearest-even."""
    scaled = array.array("f", (max(-1, min(1, x)) * 32767 for x in samples))
    return array.array("h", map(round, scaled))


def nearest(samples):
    return array.array("h", (max(-SCALE, min(SCALE - 1, round(x * SCALE))) for x in samples))


def dithered(samples):
    # Non-subtractive TPDF dither: independent uniforms, triangular
    # distribution, 2 LSB peak to peak. Fixed seed per trial for repeatability.
    # A production stream would keep its RNG state across consecutive blocks.
    noise = random.Random(SEED)
    values = (round(x * SCALE + noise.random() - noise.random()) for x in samples)
    return array.array("h", (max(-SCALE, min(SCALE - 1, value)) for value in values))


def db(ratio):
    return round(20 * math.log10(ratio), 3) if ratio > 0 else None


def rms(values):
    return math.sqrt(math.fsum(x * x for x in values) / len(values))


def tone_metrics(samples, converted, basis):
    def projection(pair):
        return 2 * math.hypot(*(sum(x * y for x, y in zip(converted, wave))
                                for wave in pair)) / len(samples)

    amps = [projection(pair) for pair in basis]
    harmonics = math.sqrt(sum(x * x for x in amps[1:]))
    error = [output - source * SCALE for source, output in zip(samples, converted)]
    return {
        "fundamental_peak_dbfs": db(amps[0] / SCALE),
        "thd_2_to_10_dbc": db(harmonics / amps[0]) if amps[0] else None,
        "error_rms_dbfs": db(rms(error) / SCALE),
    }


def silence_metrics(pcm):
    return {"rms_dbfs": db(rms(pcm) / SCALE), "peak_lsb": max(map(abs, pcm)),
            "nonzero_samples": sum(value != 0 for value in pcm), "total_samples": len(pcm)}


def run():
    phases = [2 * math.pi * FREQUENCY * i / RATE for i in range(RATE)]
    basis = [(array.array("d", (math.sin(h * p) for p in phases)),
              array.array("d", (math.cos(h * p) for p in phases))) for h in range(1, 11)]
    signals = {level: array.array("f", (10 ** (level / 20) * x for x in basis[0][0]))
               for level in (-3, -60, -90, -100)}
    grid = range(-SCALE, SCALE)
    pcm_grid = array.array("f", (k / SCALE for k in grid))
    digital_silence = array.array("f", [0.0]) * RATE
    result = {}
    for name, convert in (("production", production), ("prototype_32767", baseline),
                          ("full_range_nearest", nearest),
                          ("full_range_tpdf", dithered)):
        recovered = convert(pcm_grid)
        result[name] = {
            "grid_exact": sum(a == b for a, b in zip(grid, recovered)),
            "grid_total": len(grid),
            "grid_peak_error_lsb": max(abs(a - b) for a, b in zip(grid, recovered)),
            "tones": {str(level): tone_metrics(signal, convert(signal), basis)
                      for level, signal in signals.items()},
            "quantised_silence": silence_metrics(convert(digital_silence)),
        }
    result["production_keepalive"] = silence_metrics(array.array("h", b"".join(bridge.NOISE)))
    return result


def display(value):
    return "    n/a" if value is None else f"{value:7.2f}"


def check_24bit_grid():
    """Verify every signed 24-bit integer through the production wire converter."""
    scale = 1 << 23
    for start in range(-scale, scale, 8192):
        codes = range(start, start + 8192)
        samples = array.array("f", (code / scale for code in codes))
        expected = b"".join(code.to_bytes(3, "little", signed=True) for code in codes)
        if bridge.pcm24(samples.tobytes()) != expected:
            raise RuntimeError(f"PCM24 conversion mismatch in block starting at {start}")
    return scale * 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit all measured values as JSON")
    parser.add_argument("--check-24bit-grid", action="store_true", help="test every signed 24-bit code")
    args = parser.parse_args()
    if args.check_24bit_grid:
        count = check_24bit_grid()
        print(json.dumps({"exact_24bit_codes": count}) if args.json else f"{count:,} PCM24 codes preserved")
        return
    measured = run()
    if args.json:
        print(json.dumps(measured, indent=2, allow_nan=False))
        return
    print("997 Hz, 48 kHz float32 input, one second per tone")
    print("Conversion          Input peak    Fundamental  Harmonics 2–10   RMS error")
    for name in ("production", "prototype_32767", "full_range_nearest", "full_range_tpdf"):
        item = measured[name]
        for level, row in item["tones"].items():
            print(f"{name:19s} {level:>4s} dBFS   "
                  f"{display(row['fundamental_peak_dbfs'])} dBFS   "
                  f"{display(row['thd_2_to_10_dbc'])} dBc  {display(row['error_rms_dbfs'])} dBFS")
        print(f"  Exact grid round trips: {item['grid_exact']}/{item['grid_total']}. "
              f"Peak error: {item['grid_peak_error_lsb']} LSB.")
        silence = item["quantised_silence"]
        print(f"  Silence before transport: {silence['nonzero_samples']} nonzero samples "
              f"of {silence['total_samples']}; peak {silence['peak_lsb']} LSB.")
    keepalive = measured["production_keepalive"]
    print(f"Production keepalive when a whole block is zero: {keepalive['rms_dbfs']} dBFS RMS, "
          f"{keepalive['peak_lsb']} LSB peak over {keepalive['total_samples']} samples.")


if __name__ == "__main__":
    main()
