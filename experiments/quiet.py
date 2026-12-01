"""Experimental WAV16 silence keepalive. Run this file to measure both signals offline.

Only a complete zero-valued PCM block is eligible for substitution by the transport.
This includes startup and underrun filler. In this context silence means integer
PCM silence; a float input below the converter's resolution can also quantise to zero.
"""

import array
import cmath
import contextlib
import json
import math
from pathlib import Path
import random
import sys
from unittest.mock import patch


def blocks(frames):
    """One balanced two-frame impulse in the middle third of each 10 ms block."""
    if frames < 6:
        raise ValueError("Block too short for a balanced impulse.")
    rng = random.Random(7731)
    result = []
    for _ in range(257):
        start = rng.randrange(frames // 3, 2 * frames // 3 - 1)
        sign = rng.choice((-1, 1))
        pcm = array.array("h", [0]) * (frames * 2)
        pcm[2 * start:2 * start + 4] = array.array("h", [sign, -sign, -sign, sign])
        result.append(pcm.tobytes())
    return result


@contextlib.contextmanager
def install(bridge):
    """Use around bridge.run() in a dedicated WAV16 experiment process."""
    if (bridge.RATE != 48000 or bridge.FRAMES != 480 or bridge.BLOCK != 1920
            or len(bridge.SILENCE) != bridge.BLOCK or bridge.HEADER[:4] != b"RIFF"):
        raise ValueError("The sparse keepalive requires the standard 48 kHz WAV16 path.")
    with patch.object(bridge, "NOISE", blocks(bridge.FRAMES)):
        yield


@contextlib.contextmanager
def live_zero(bridge):
    """Retain the startup keepalive, then pass digital silence during live audio."""
    base = bridge.Stream
    class TrialStream(base):
        def pace(self, writer, own):
            # Identify the transport's placeholder by identity. Genuine samples
            # with coincidentally identical bytes must still pass through.
            noise = self.wave.noise if hasattr(self, "wave") else bridge.NOISE
            placeholders = {id(block) for block in noise}
            silence = bytes(len(noise[0]))
            stream = self
            class Sink:
                def write(self, block):
                    return writer.write(silence if stream.live and id(block) in placeholders else block)
            super().pace(Sink(), own)
    with patch.object(bridge, "Stream", TrialStream):
        yield


def fft(samples):
    """Radix-2 Fourier transform of one zero-padded measurement block."""
    if len(samples) == 1:
        return samples
    even = fft(samples[::2])
    odd = fft(samples[1::2])
    rotated = [z * cmath.exp(-2j * math.pi * k / len(samples)) for k, z in enumerate(odd)]
    return [x + y for x, y in zip(even, rotated)] + [x - y for x, y in zip(even, rotated)]


def band_energy(table, rate):
    """Sum per-block channel power in 93.75 Hz bins, including DC and Nyquist."""
    powers = [0.0] * 257
    for block in table:
        pcm = array.array("h", block)
        for channel in (pcm[::2], pcm[1::2]):
            if len(channel) != 480:
                raise ValueError("The spectral analysis expects 480-frame blocks.")
            transformed = fft(list(channel) + [0.0] * 32)
            for k in range(len(powers)):
                weight = 1 if k in (0, 256) else 2
                powers[k] += weight * abs(transformed[k]) ** 2
    total = sum(powers)
    return {
        "below_1khz_percent": round(100 * sum(p for k, p in enumerate(powers)
                                             if k * rate / 512 < 1000) / total, 5),
        "at_or_above_12khz_percent": round(100 * sum(p for k, p in enumerate(powers)
                                                    if k * rate / 512 >= 12000) / total, 5),
    }


def rms_dbfs(samples):
    rms = math.sqrt(sum(x * x for x in samples) / len(samples))
    return round(20 * math.log10(rms / 32768), 4) if rms else None


def measure(table, rate):
    pcm = array.array("h", b"".join(table))
    left, right = pcm[::2], pcm[1::2]
    active = [i for i, (l, r) in enumerate(zip(left, right)) if l or r]
    # Include the run spanning the last block and the first block of the next cycle.
    gaps = [b - a - 1 for a, b in zip(active, active[1:] + [len(left) + active[0]])]
    frames_per_block = len(left) // len(table)
    boundary_steps = [abs(ch[i] - ch[i - 1]) for ch in (left, right)
                      for i in range(0, len(ch), frames_per_block)]
    return dict(peak_lsb=max(map(abs, pcm)), rms_dbfs=rms_dbfs(pcm),
                dc_lsb_per_channel=[round(sum(ch) / len(ch), 7) for ch in (left, right)],
                mono_average_rms_dbfs=rms_dbfs([(l + r) / 2 for l, r in zip(left, right)]),
                nonzero_frame_percent=round(100 * len(active) / len(left), 4),
                longest_zero_run_ms=round(1000 * max(gaps) / rate, 4),
                max_block_boundary_step_lsb=max(boundary_steps),
                pattern_period_ms=1000 * len(left) / rate, **band_energy(table, rate))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
    import bridge
    results = {"reference": measure(bridge.NOISE, bridge.RATE)}
    with install(bridge):
        results["sparse_side"] = measure(bridge.NOISE, bridge.RATE)
    # null mono RMS denotes exact digital zero (negative infinity dBFS).
    print(json.dumps(results, indent=2))
