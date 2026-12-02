"""Experimental WAV sender pacing for an isolated, explicitly selected test session.

'ramp' changes only startup: spread trim across 300 consecutive 10 ms blocks,
then settle for 200 ms. 'pull' keeps the original startup and clocks live output
from capture arrivals. Test a two- or three-block reservoir for low local delay.
"""

from collections import deque
from contextlib import contextmanager, ExitStack
import threading
import time
from unittest.mock import patch


def startup_time(index, trim_ms, mode):
    """Deadline relative to stream open, including all trim through this block."""
    if mode == "ramp":
        progress = max(0, min(300, index - 99))
        return .01 * index + trim_ms / 1000 * progress / 300
    first = min(trim_ms, 200) // 5
    second = (trim_ms - min(trim_ms, 200)) // 5
    pauses = max(0, min(first, index - 99)) + max(0, min(second, index - 199))
    return .01 * index + pauses * .005


def valid(stream, own):
    return not stream.stop.is_set() and own == stream.generation and stream.lease.valid()


def write_block(stream, writer, block, own):
    # The real HTTP writer inherits the production one-second socket timeout.
    # Check again after taking a block or waiting on capture. One write = 10 ms.
    if not valid(stream, own):
        return False
    writer.write(block)
    stream.last_write = time.monotonic()
    return True


def run_pacer(bridge, stream, writer, own, mode):
    start = time.monotonic()
    warm = 420 if mode == "ramp" else 260
    trim = stream.trim
    # WAV content length includes the keepalive blocks. Keep both paths finite.
    remaining = bridge.SIZE // bridge.BLOCK - warm
    for index in range(warm):
        due = start + startup_time(index, trim, mode)
        if stream.stop.wait(max(0, due - time.monotonic())):
            return
        if not write_block(stream, writer, bridge.NOISE[index % len(bridge.NOISE)], own):
            return
    first_live = start + startup_time(warm, trim, mode)
    if stream.stop.wait(max(0, first_live - time.monotonic())):
        return
    with stream.lock:
        if not valid(stream, own):
            return
        stream.cap.start_live(stream.cushion)
        stream.live = True
        bridge.emit("live_ready", trim_ms=trim, cushion_ms=stream.cushion * 10, pacing=mode)
    if mode == "pull":
        pull(bridge, stream, writer, own, remaining)
        return
    drift = 0.0
    for i in range(remaining):
        if i:
            with stream.cap.lock:
                error = stream.cap.target - len(stream.cap.queue)
            drift += max(-.000001, min(.000001, error * .0000002))
            due = first_live + i * .01 + drift
            if stream.stop.wait(max(0, due - time.monotonic())):
                return
        with stream.lock:
            if not valid(stream, own):
                return
            block = stream.cap.take()
        if block == bridge.SILENCE:
            block = bridge.NOISE[(warm + i) % len(bridge.NOISE)]
        if not write_block(stream, writer, block, own):
            return


def pull(bridge, stream, writer, own, count):
    """Wait for actual capture on starvation; never fabricate or repeat a live frame."""
    cap = stream.cap
    last = None
    long_gaps = 0
    longest = 0
    try:
        for index in range(count):
            while True:
                with cap.arrival:
                    while valid(stream, own):
                        now = time.monotonic()
                        depth = len(cap.queue)
                        # Spend the reservoir at the normal rate during late callbacks.
                        # Catch up at up to 2x when a callback delivers a batch.
                        since = float("inf") if last is None else now - last
                        interval = .005 if depth > stream.cushion else .010
                        if depth and since >= interval:
                            break
                        timeout = max(0, interval - since) if depth else .020
                        cap.arrival.wait(timeout=min(.020, timeout))
                    else:
                        return
                # Same lock order as Stream.send: a superseded connection must
                # never dequeue data after another generation has taken over.
                with stream.lock:
                    if not valid(stream, own):
                        return
                    with cap.lock:
                        if cap.queue:
                            block = cap.queue.popleft()
                            if isinstance(block, tuple):
                                _, block = block  # Timestamped native capture.
                            cap.sent += 1
                            break
            if block == bridge.SILENCE:
                block = bridge.NOISE[index % len(bridge.NOISE)]
            if not write_block(stream, writer, block, own):
                return
            if last is not None:
                gap = stream.last_write - last
                longest = max(longest, gap)
                long_gaps += int(gap > .020)
            last = stream.last_write
    finally:
        bridge.emit("pacing_stats", pacing="pull", gaps_over_20ms=long_gaps,
                    max_write_gap_ms=round(longest * 1000, 2))


@contextmanager
def install(bridge, mode):
    """Apply within a dedicated WAV trial process, enclosing capture and teardown."""
    if mode not in {"ramp", "pull"}:
        raise ValueError("Expected ramp or pull pacing")

    class TrialStream(bridge.Stream):
        def pace(self, writer, own):
            run_pacer(bridge, self, writer, own, mode)

    class ArrivalCapture(bridge.Capture):
        def pump(self):
            # Capture.pump appends under self.lock. Share the lock for notification
            # and inspection, keeping its independent startup-ready event latched.
            self.arrival = threading.Condition(self.lock)
            arrival = self.arrival

            class NotifyingQueue(deque):
                def append(self, item):
                    super().append(item)
                    arrival.notify()

            self.queue = NotifyingQueue(self.queue, maxlen=self.queue.maxlen)
            super().pump()

    with ExitStack() as stack:
        stack.enter_context(patch.object(bridge, "Stream", TrialStream))
        if mode == "pull":
            stack.enter_context(patch.object(bridge, "Capture", ArrivalCapture))
        yield
