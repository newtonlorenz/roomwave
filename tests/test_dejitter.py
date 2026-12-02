import contextlib
from dataclasses import replace
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "experiments"), str(ROOT / "engine")]
import bridge
import dejitter
import microframes
import warmup


class Fixture:
    def __init__(self, lead, write_cost=0):
        self.now = 12.
        self.origin = self.now
        self.writes = []
        self.waits = []
        self.stopped = False
        self.on_wait = None
        self.cost = write_cost
        self.generation = 1
        self.lease = True
        self.cap = SimpleNamespace(lock=threading.Lock(), queue=[], last_capture=self.now, error=None)
        self.stream = SimpleNamespace(live=True, lock=threading.Lock(), cap=self.cap, stop=self,
                                      permitted=lambda own: self.lease and own == self.generation and not self.stopped)
        self.clock = dejitter.SourceClock(lead)
        self.sender = dejitter.ClockedWriter(self.stream, self, self.generation, self.clock)

    def wait(self, duration):
        self.waits.append(duration)
        self.now += duration
        if self.on_wait:
            self.on_wait()
        return self.stopped

    def write(self, block):
        self.writes.append((self.now - self.origin, block))
        self.now += self.cost

    def frame(self, sequence, arrival, source_estimate=None):
        self.now = max(self.now, self.origin + arrival)
        self.cap.last_capture = self.origin + (arrival if source_estimate is None else source_estimate)
        payload = sequence.to_bytes(3, "little") * 480  # includes exact digital silence at sequence 0
        with patch.object(dejitter.time, "monotonic", lambda: self.now):
            self.sender.write(payload)


class DejitterTests(unittest.TestCase):
    def test_deadlines_referenced_to_samples_even_with_write_cost(self):
        for lead in (5, 10):
            f = Fixture(lead, write_cost=.0013)
            for i in range(120):
                f.frame(i, i * .005)
            self.assertEqual(len(f.writes), 120)
            for i, (stamp, payload) in enumerate(f.writes):
                self.assertAlmostEqual(stamp, i * .005 + lead / 1000, places=8)
                self.assertEqual(payload, i.to_bytes(3, "little") * 480)
            self.assertEqual(f.clock.late_frames, 0)

    def test_late_batch_is_repaid_and_original_clock_is_recovered(self):
        f = Fixture(5, write_cost=.00018)
        for i in range(80):
            available = .095 if 10 <= i <= 19 else i * .005
            f.frame(i, available)
        self.assertEqual([int.from_bytes(block[:3], "little") for _, block in f.writes], list(range(80)))
        self.assertEqual(len(f.writes), 80)
        for j in range(11, 19):
            gap = f.writes[j][0] - f.writes[j - 1][0]
            self.assertAlmostEqual(gap, dejitter.CATCHUP_GAP)
        for j in range(20, 80):
            self.assertAlmostEqual(f.writes[j][0], j * .005 + .005)
        self.assertGreater(f.clock.late_frames, 0)

    def test_drift_tracks_capture_clock_without_modifying_sample_count(self):
        for ppm in (-300, 300):
            clock = dejitter.SourceClock(5)
            first = 41.
            max_error = 0
            for i in range(16000):
                nominal = first + i * .005 * (1 + ppm / 1e6)
                # Occasional delayed callbacks are observations, not a phase reset.
                observed = nominal + (.003 if i % 23 in {3, 4} else 0)
                due = clock.deadline(observed, observed)
                clock.last_start = max(observed, due)
                if i > 3000:
                    max_error = max(max_error, abs(due - nominal - .005))
            self.assertLess(max_error, .0011)
            self.assertEqual(clock.frames, 16000)
            self.assertLessEqual(abs(clock.slew), dejitter.MAX_SLEW)

    def test_lost_lease_stop_or_generation_during_wait_prevents_write(self):
        for key in ("lease", "stopped", "generation"):
            f = Fixture(5)
            f.on_wait = lambda: setattr(f, key, {"lease": False, "stopped": True, "generation": 2}[key])
            with self.assertRaises(ConnectionAbortedError):
                f.frame(0, 0)
            self.assertEqual(f.writes, [])
            self.assertIsNone(f.cap.error)

    def test_long_capture_stall_and_overslept_timer_fail_without_replaying_backlog(self):
        for source_stall in (True, False):
            f = Fixture(5)
            f.frame(0, 0)
            if not source_stall:
                f.on_wait = lambda: setattr(f, "now", f.now + .2)
            with self.assertRaisesRegex(TimeoutError, "100 ms"):
                f.frame(1, .2 if source_stall else .005)
            self.assertIsInstance(f.cap.error, RuntimeError)
            self.assertEqual(len(f.writes), 1)

    def test_finite_wav24_stream_through_the_installed_sender(self):
        f = Fixture(5, write_cost=.0002)
        f.is_set = lambda: f.stopped
        wave = replace(bridge.wave_format("wav24"), blocks=174)
        cap = SimpleNamespace(wave=wave, lock=threading.Lock(), queue=[], last_capture=0.,
                              error=None, sent=0, start_live=lambda reserve: self.assertEqual(reserve, 0))
        with contextlib.ExitStack() as stack:
            stack.enter_context(warmup.install(bridge, "short"))
            stack.enter_context(microframes.install(bridge, 5))
            stack.enter_context(dejitter.install(bridge, lead_ms=5))
            stack.enter_context(patch.object(dejitter.time, "monotonic", lambda: f.now))
            events = stack.enter_context(patch.object(bridge, "emit"))
            stream = bridge.Stream(cap, None, f, 375, 0)
            # The separate room supervisor normally refreshes the lease during warm-up.
            stack.enter_context(patch.object(stream.lease, "valid", return_value=True))
            live_start = f.origin + warmup.deadlines("short", 375)[-1]
            def input_frame(own):
                cap.last_capture = live_start + cap.sent * .005
                f.now = max(f.now, cap.last_capture)
                return cap.sent.to_bytes(3, "little") * 480
            stack.enter_context(patch.object(stream, "next_frame", side_effect=input_frame))
            stream.pace(f, stream.generation)
        self.assertEqual(cap.sent, 8)
        self.assertEqual([block for _, block in f.writes[:170]], [wave.noise[i % 64] for i in range(170)])
        for i, (stamp, block) in enumerate(f.writes[170:]):
            self.assertAlmostEqual(stamp, live_start - f.origin + (i + 1) * .005)
            self.assertEqual(block, i.to_bytes(3, "little") * 480)
        self.assertEqual(events.call_args_list[-1].args, ("dejitter_stats",))
        self.assertEqual(events.call_args_list[-1].kwargs["scheduled_frames"], 8)

    def test_overlay_preserves_selected_warmup_and_restores_stream(self):
        original = bridge.Stream
        with contextlib.ExitStack() as stack:
            stack.enter_context(warmup.install(bridge, "short"))
            stack.enter_context(microframes.install(bridge, 5))
            inherited = bridge.Stream
            stack.enter_context(dejitter.install(bridge, lead_ms=5))
            self.assertIs(bridge.Stream.warmup, inherited.warmup)
            self.assertIs(bridge.Stream.send, inherited.send)
            self.assertIs(bridge.Stream.next_frame, inherited.next_frame)
            self.assertIs(bridge.Stream.permitted, inherited.permitted)
            f = Fixture(5)
            f.stream.live = False
            f.sender.write(b"unchanged startup")
            self.assertEqual(f.writes, [(0., b"unchanged startup")])
            self.assertEqual(f.waits, [])
        self.assertIs(original, bridge.Stream)
        for lead in (0, 20):
            with self.assertRaises(ValueError), dejitter.install(bridge, lead):
                pass


if __name__ == "__main__":
    unittest.main()
