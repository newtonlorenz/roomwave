"""Short, opt-in envelopes for comparing live music with the local microphone."""

import math
import queue
import threading
import time


RATE = 48000
BIN = 240  # Five milliseconds of stereo float32.


def energies(raw, end):
    """Return bin centres and two log-power bands. Never emit PCM samples."""
    samples = memoryview(raw).cast('f')
    frames = len(samples) // 2
    points = []
    for first in range(0, frames - BIN + 1, BIN):
        broad = detail = 0.0
        previous = None
        for i in range(2 * first, 2 * (first + BIN), 2):
            value = (samples[i] + samples[i + 1]) * 0.5
            broad += value * value
            if previous is not None:
                detail += (value - previous) ** 2
            previous = value
        if math.isfinite(broad) and math.isfinite(detail):
            centre = end - (frames - first - BIN / 2) / RATE
            points.append([round(centre * 1000, 2), round(10 * math.log10(max(1e-10, broad / BIN)), 1),
                           round(10 * math.log10(max(1e-10, detail / BIN)), 1)])
    return points


class MusicReference:
    def __init__(self):
        self.frames = queue.Queue(maxsize=24)
        self.cancelled = threading.Event()

    @classmethod
    def start(cls, identifier, capture, emit):
        # Only the private command-pipe reader starts a measurement. Repeated
        # clicks, malformed commands, and stale generations cannot stack workers.
        if type(identifier) is not int or not 1 <= identifier <= 2**31 - 1:
            return
        previous = getattr(capture, 'music_reference', None)
        if previous is not None:
            return
        active = cls()
        capture.music_reference = active
        threading.Thread(target=active.run, args=(identifier, capture, emit), daemon=True).start()

    def offer(self, raw, end):
        try:
            self.frames.put_nowait((raw, end))
        except queue.Full:
            # Missing coverage makes the estimate inconclusive. The audio writer
            # must never wait for the optional measurement.
            pass

    def cancel(self):
        self.cancelled.set()

    def run(self, identifier, capture, emit):
        end = time.monotonic() + 8.0
        batch = []
        try:
            while not self.cancelled.is_set() and time.monotonic() < end:
                try:
                    raw, stamp = self.frames.get(timeout=.1)
                except queue.Empty:
                    continue
                batch.extend(energies(raw, stamp))
                del raw
                if len(batch) >= 40:
                    emit('music_reference', id=identifier, points=batch)
                    batch = []
            if batch and not self.cancelled.is_set():
                emit('music_reference', id=identifier, points=batch)
        finally:
            if capture.music_reference is self:
                capture.music_reference = None
