"""Finite, synthetic 48 kHz stereo PCM24LE fixtures for Roomwave soak measurements."""

import functools
import math
import random

RATE = 48000
FRAME_BYTES = 6
SILENT_FRAMES = 5 * RATE
FADE_FRAMES = RATE // 200
PEAK_CODE = 20000  # Below -52.4 dBFS, including when a channel is rounded to PCM16.
SCALE = 1 << 23


@functools.lru_cache(maxsize=1)
def _tile():
    """One seamless second. Different carriers and phases spread energy across each channel."""
    bands = ((83, 257, 521, 877, 2371, 3967, 6907, 11243),
             (113, 337, 673, 967, 2593, 4721, 7901, 12853))
    channels = []
    for channel, carriers in enumerate(bands):
        rng = random.Random(4901 + channel)
        phases = [rng.random() * math.tau for _ in carriers]
        signal = []
        for i in range(RATE):
            t = math.tau * i / RATE
            # Integer-Hz carriers and modulation repeat without a step at the
            # join. Even the nearest sidebands stay far from the 1373 Hz marker.
            low = sum(math.sin(f * t + phase) for f, phase in zip(carriers[:4], phases[:4]))
            high = sum(math.sin(f * t + phase) for f, phase in zip(carriers[4:], phases[4:]))
            signal.append(low * (.7 + .25 * math.sin((3 + channel) * t)) +
                          high * (.4 + .20 * math.sin((9 + channel) * t)))
        gain = PEAK_CODE / max(map(abs, signal))
        channels.append([round(x * gain) for x in signal])
    return b"".join(code.to_bytes(3, "little", signed=True)
                    for frame in zip(*channels) for code in frame)


def make_bed(frame_count):
    """Return mutable stereo PCM24LE with five seconds of quiet lead-in and a 5 ms fade."""
    if frame_count < 0:
        raise ValueError("Frame count must be non-negative.")
    data = bytearray(frame_count * FRAME_BYTES)
    if frame_count <= SILENT_FRAMES:
        return data
    tile = _tile()
    start = SILENT_FRAMES * FRAME_BYTES
    for offset in range(start, len(data), len(tile)):
        count = min(len(tile), len(data) - offset)
        data[offset:offset + count] = tile[:count]
    for i in range(min(FADE_FRAMES, frame_count - SILENT_FRAMES)):
        gain = .5 - .5 * math.cos(math.pi * i / FADE_FRAMES)
        for channel in (0, 1):
            offset = start + i * FRAME_BYTES + 3 * channel
            val = int.from_bytes(data[offset:offset + 3], "little", signed=True)
            data[offset:offset + 3] = round(val * gain).to_bytes(3, "little", signed=True)
    return data


def add_pulse(data, start_frame, frame_count, marker_channel="both"):
    """Mix the calibration tone into selected PCM24 channels, leaving the other bed samples intact."""
    sides = {"both": (0, 1), "left": (0,), "right": (1,)}
    if marker_channel not in sides:
        raise ValueError("Marker channel must be both, left or right.")
    channels = sides[marker_channel]
    if (len(data) % FRAME_BYTES or start_frame < 0 or frame_count < 1
            or start_frame + frame_count > len(data) // FRAME_BYTES):
        raise ValueError("Pulse must fit within complete stereo frames.")
    for i in range(frame_count):
        envelope = min(1, i / FADE_FRAMES, (frame_count - 1 - i) / FADE_FRAMES)
        marker = round(8500 * 256 * envelope * math.sin(2 * math.pi * 1373 * i / RATE))
        for channel in channels:
            offset = FRAME_BYTES * (start_frame + i) + 3 * channel
            bed = int.from_bytes(data[offset:offset + 3], "little", signed=True)
            code = max(-SCALE, min(SCALE - 1, bed + marker))
            data[offset:offset + 3] = code.to_bytes(3, "little", signed=True)
