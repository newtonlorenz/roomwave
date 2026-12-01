"""Experimental 10/20 ms reservoirs for the production 5 ms arrival sender.

The zero-reserve control uses the production Immediate classes directly.
Install before wrapping pcm16/pcm24 or Stream in a dedicated acoustic trial.
"""

import contextlib
import time
from unittest.mock import patch


@contextlib.contextmanager
def install(bridge, step_ms, reserve_ms=0):
    if step_ms != 5:
        raise ValueError("The capture helper requests 5 ms chunks; use step_ms=5.")
    if reserve_ms not in (0, 10, 20):
        raise ValueError("Choose a 0, 10 or 20 ms live reserve.")
    reserve_chunks = int(reserve_ms // step_ms)
    tick = step_ms / 1000

    class ReservoirStream(bridge.ArrivalStream):
        def pace(self, writer, own):
            if not self.warmup(writer, own) or not self.prime(own):
                return
            with self.lock:
                if not self.permitted(own):
                    return
                bridge.emit("live_ready", format=f"wav{self.wave.bits}", trim_ms=self.trim,
                            cushion_ms=reserve_ms, step_ms=step_ms, retained_chunks=reserve_chunks)
            due = time.monotonic()
            for _ in range((self.wave.blocks - self.warm_blocks) * 2):
                if self.stop.wait(max(0, due - time.monotonic())) or not self.write_next(writer, own):
                    return
                with self.cap.lock:
                    depth = len(self.cap.queue)
                # Replenish the reserve gradually. Bound catch-up to 1.25x even
                # after a long pause in delivery.
                period = tick
                if depth > reserve_chunks:
                    period = tick * .8
                elif depth < reserve_chunks - 1:
                    period = tick * 1.05
                due = max(due + period, self.last_write + tick * .8)

        def prime(self, own):
            cap = self.cap
            deadline = time.monotonic() + 1
            oldest_age = (reserve_chunks + 1) * tick
            while self.permitted(own):
                with self.lock:
                    if not self.permitted(own):
                        return False
                    with cap.arrival:
                        now = time.monotonic()
                        # Mutate only this generation's pre-live queue. Reject old
                        # tails left by a capture callback that stalled during warmup.
                        while cap.queue and (len(cap.queue) > reserve_chunks
                                             or now - cap.queue[0][0] > oldest_age):
                            cap.queue.popleft()
                        if len(cap.queue) == reserve_chunks:
                            cap.target = reserve_chunks
                            cap.live = self.live = True
                            return True
                with cap.arrival:
                    if cap.error or cap.pump_done.is_set():
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        cap.error = RuntimeError("Could not fill the live audio reserve.")
                        return False
                    if len(cap.queue) < reserve_chunks:
                        cap.arrival.wait(min(.05, remaining))
            return False

    stream_type = ReservoirStream if reserve_chunks else bridge.ArrivalStream
    with patch.multiple(bridge, Stream=stream_type, Capture=bridge.ArrivalCapture):
        yield
