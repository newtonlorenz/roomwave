"""Offline CPU comparison with the original 5 ms Roomwave converter on this Mac.

Run python3 experiments/pcm_cpu.py --verify-grid for paired timings plus every
16- and 24-bit PCM input code. The baseline revision must exist in the clone.
No capture helper, audio hardware, speaker, network or third-party library is used.
"""

import argparse
import array
import importlib.util
import math
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
import bridge

BASELINE = "63fd8ae6e11569fc0dff8231637bb8d41dec37de"


def load_baseline(directory):
    path = Path(directory) / "baseline.py"
    path.write_bytes(subprocess.check_output(["git", "show", f"{BASELINE}:engine/bridge.py"], cwd=ROOT))
    spec = importlib.util.spec_from_file_location("roomwave_pcm_baseline", path)
    previous = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = previous
    spec.loader.exec_module(previous)
    return previous


def inputs(frames):
    """Eight distinct native float32 stereo blocks per case, prepared before timing."""
    cases = {kind: [] for kind in ("music", "quiet", "silence", "clipped")}
    for block in range(8):
        stereo = array.array("f")
        for i in range(frames):
            t = (block * frames + i) / 48000
            stereo.extend([.46 * math.sin(2 * math.pi * 233 * t) + .27 * math.sin(2 * math.pi * 1711 * t),
                           .43 * math.sin(2 * math.pi * 377 * t) + .22 * math.sin(2 * math.pi * 2743 * t)])
        cases["music"].append(bytearray(stereo.tobytes()))
        cases["quiet"].append(bytearray(array.array("f", (x * .000032 for x in stereo)).tobytes()))
        cases["clipped"].append(bytearray(array.array("f", (x * 2.4 for x in stereo)).tobytes()))
        cases["silence"].append(bytearray(frames * 8))
    return cases


def batch(convert, blocks, cycles):
    start = time.process_time_ns()
    for _ in range(cycles):
        for raw in blocks:
            convert(raw)
    return (time.process_time_ns() - start) / (cycles * len(blocks) * 1000)


def verify_grid(previous):
    for bits in (16, 24):
        scale = 1 << (bits - 1)
        old = getattr(previous, f"pcm{bits}")
        new = getattr(bridge, f"pcm{bits}")
        for first in range(-scale, scale, 8192):
            integers = array.array("h" if bits == 16 else "i", range(first, first + 8192))
            raw = array.array("f", (v / scale for v in integers)).tobytes()
            expected = bytearray(integers.tobytes())
            if bits == 24:
                del expected[3::4]
            if new(raw) != expected or old(raw) != expected:
                raise RuntimeError(f"PCM{bits} grid mismatch in block starting at {first}")
        print(f"PCM{bits}: all {2 * scale:,} codes exact in both converters")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--cycles", type=int, default=12, help="cycles through eight blocks per timed batch")
    parser.add_argument("--verify-grid", action="store_true")
    args = parser.parse_args()
    if min(args.cycles, args.rounds) < 1:
        parser.error("Use positive cycles and rounds")
    with tempfile.TemporaryDirectory() as work:
        previous = load_baseline(work)
        print(f"CPython {platform.python_version()}, {platform.machine()}, baseline {BASELINE[:12]}")
        print(f"{args.rounds} paired rounds of {8 * args.cycles} blocks per converter and case; "
              "median CPU microseconds per stereo block")
        print("frames  depth  input      baseline_us  current_us  speedup  current_%core")
        for frames in (240, 480):
            cases = inputs(frames)
            for bits in (16, 24):
                # Immediate sends 5 ms blocks without idle replacement. The 10 ms
                # standard path also checks for true digital silence.
                entry = "encode" if frames == 240 else "capture_block"
                old = getattr(previous.wave_format(f"wav{bits}"), entry)
                new = getattr(bridge.wave_format(f"wav{bits}"), entry)
                for name, blocks in cases.items():
                    if any(old(raw) != new(raw) for raw in blocks):
                        raise RuntimeError(f"Output mismatch in {name}")
                    batch(old, blocks, 1)
                    batch(new, blocks, 1)
                    times = {old: [], new: []}
                    for n in range(args.rounds):
                        for convert in ((old, new) if n % 2 == 0 else (new, old)):
                            times[convert].append(batch(convert, blocks, args.cycles))
                    before = statistics.median(times[old])
                    after = statistics.median(times[new])
                    percent = after / (1e6 * frames / 48000) * 100
                    print(f"{frames:6d} {bits:6d}  {name:<9} {before:11.2f} {after:11.2f} "
                          f"{before / after:7.2f}x {percent:13.3f}", flush=True)
        if args.verify_grid:
            verify_grid(previous)


if __name__ == "__main__":
    main()
