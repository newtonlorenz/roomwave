"""Research-only absolute-deadline pacing for the native 240-frame WAV sender.

Enter install(bridge, lead_ms=5 or 10) after warmup.install and the zero-reserve
microframes.install. No capture, format, transport control or discovery changes.
"""

from contextlib import contextmanager
import math
import time
from unittest.mock import patch


TICK = 240 / 48000
WINDOW = 200                 # one nominal second of source samples
MAX_SLEW = TICK * 500e-6     # +/-500 ppm, applied to source time only
CATCHUP_GAP = TICK / 10      # up to ten overdue chunks per 5 ms
MAX_LATE = .100              # abort a stale session instead of replaying a backlog


class SourceClock:
    def __init__(self, lead_ms):
        self.lead = lead_ms / 1000
        self.epoch = None
        self.frames = 0
        self.phase = self.slew = 0.0
        self.window_min = math.inf
        self.nominal_due = self.last_start = None
        self.late_frames = 0
        self.worst_lag = 0.0

    def deadline(self, now, source_observation):
        if self.epoch is None:
            # At transition the capture queue was cleared. Never add more than
            # the selected lead after the first actual input has become available.
            self.epoch = min(now, source_observation)
        self.phase += self.slew
        nominal = self.epoch + self.frames * TICK + self.phase
        due = nominal + self.lead
        self.nominal_due = due
        self.check_lag(now)

        # Capture delivery can be late, especially when callbacks coalesce.
        # Track the earliest phase observed per second, then repay its offset
        # slowly. Socket write duration never advances the sample clock.
        self.window_min = min(self.window_min, source_observation - nominal)
        self.frames += 1
        if self.frames % WINDOW == 0:
            self.slew = max(-MAX_SLEW, min(MAX_SLEW, self.window_min / WINDOW))
            self.window_min = math.inf
        if self.last_start is not None:
            due = max(due, self.last_start + CATCHUP_GAP)
        return due

    def check_lag(self, now):
        lag = now - self.nominal_due
        self.worst_lag = max(self.worst_lag, lag)
        if lag > MAX_LATE:
            raise TimeoutError("The live audio clock fell over 100 ms behind.")
        return lag


class ClockedWriter:
    def __init__(self, stream, writer, own, clock):
        self.stream, self.writer, self.own = stream, writer, own
        self.clock = clock

    def write(self, block):
        stream = self.stream
        if not stream.permitted(self.own):
            raise ConnectionAbortedError("Stream no longer owns the selected room.")
        if not stream.live:
            return self.writer.write(block)

        with stream.cap.lock:
            # next_frame already removed the outgoing block. The newest capture
            # and the count of newer queued samples estimate its source time
            # independently of this HTTP thread's wall-clock write timing.
            observed = stream.cap.last_capture - len(stream.cap.queue) * TICK
        now = time.monotonic()
        try:
            due = self.clock.deadline(now, observed)
            delay = due - now
            if delay > 0 and stream.stop.wait(delay):
                raise ConnectionAbortedError("Stream stopped while awaiting its deadline.")
            if not stream.permitted(self.own):
                raise ConnectionAbortedError("Stream no longer owns the selected room.")
            start = time.monotonic()
            # A stalled OS timer can also resume too late after a short requested wait.
            if self.clock.check_lag(start) > TICK:
                self.clock.late_frames += 1
        except TimeoutError as exc:
            with stream.lock:
                if stream.permitted(self.own):
                    stream.cap.error = RuntimeError(str(exc))
            raise
        self.clock.last_start = start
        return self.writer.write(block)


@contextmanager
def install(bridge, lead_ms):
    if lead_ms not in (5, 10):
        raise ValueError("Choose a 5 or 10 ms dejitter lead.")
    if not issubclass(bridge.Stream, bridge.ArrivalStream):
        raise ValueError("Install the native 5 ms arrival sender first.")

    class DejitterStream(bridge.Stream):
        def pace(self, writer, own):
            clock = SourceClock(lead_ms)
            try:
                # The underlying sender owns warm-up, stream length, native PCM,
                # generation checks, capture stalls, room lease and socket timeout.
                super().pace(ClockedWriter(self, writer, own, clock), own)
            finally:
                if clock.frames or clock.worst_lag:
                    bridge.emit("dejitter_stats", lead_ms=lead_ms, scheduled_frames=clock.frames,
                                late_frames=clock.late_frames, max_lag_ms=round(clock.worst_lag * 1000, 3),
                                final_slew_ppm=round(clock.slew / TICK * 1e6, 1))

    with patch.object(bridge, "Stream", DejitterStream):
        yield
