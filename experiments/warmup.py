"""Alternate startup schedules for a 5 ms arrival-clocked WAV stream."""
from contextlib import contextmanager
import time
from unittest.mock import patch


def deadlines(mode, trim_ms):
    """Return monotonic offsets for the filler writes and final live transition."""
    if mode == 'standard':
        # v0.4.0 reference for apples-to-apples measurements on later builds.
        blocks = 260
        stages = [(100, 5, min(trim_ms, 200)), (200, 5, max(trim_ms - 200, 0))]
    elif mode == 'short':
        # Give the renderer 800 ms of normal audio, then drain in a single stage.
        blocks = 170 if trim_ms <= 400 else 190
        stages = [(80, 5, trim_ms)]
    elif mode == 'paired':
        # Retain two distinct drain periods, with a shorter interval between
        # them and 200 ms to settle after a 375 ms trim.
        blocks = 200
        stages = [(80, 5, min(trim_ms, 200)), (145, 5, max(trim_ms - 200, 0))]
    elif mode == 'tail':
        # Preserve the known 350 ms drain. Give the receiver time to settle
        # before removing the remainder more slowly, still before live audio.
        blocks = 430
        stages = [(100, 5, min(trim_ms, 200)), (200, 5, min(max(trim_ms - 200, 0), 150)),
                  (300, 1, max(trim_ms - 350, 0))]
    else:
        raise ValueError('Unknown startup schedule')
    if trim_ms < 0 or trim_ms % 5 or any(index + amount // step > blocks for index, step, amount in stages):
        raise ValueError('Unsupported trim for this startup schedule')
    return [(10 * i + sum(min(amount, max(0, i - index + 1) * step)
                          for index, step, amount in stages)) / 1000 for i in range(blocks + 1)]


@contextmanager
def install(bridge, mode):
    class ScheduledStream(bridge.ArrivalStream):
        def warmup(self, writer, own):
            clock = deadlines(mode, self.trim)
            self.warm_blocks = len(clock) - 1
            start = time.monotonic()
            wave = self.wave
            for i, offset in enumerate(clock):
                if self.stop.wait(max(0, start + offset - time.monotonic())) or not self.permitted(own):
                    return False
                if i < self.warm_blocks:
                    writer.write(wave.noise[i % len(wave.noise)])
                    self.last_write = time.monotonic()
            return True
    with patch.object(bridge, 'ArrivalStream', ScheduledStream):
        yield
