import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / 'experiments'), str(root / 'engine')]
import bridge
import warmup


class StartupSchedules(unittest.TestCase):
    def test_product_sends_each_filler_block_on_the_measured_schedule(self):
        for bits, mode, trim in [(16, 'standard', 375), (24, 'short', 350)]:
            clock = [0.0]
            def wait(seconds):
                clock[0] += seconds
                return False
            gate = SimpleNamespace(wait=wait, is_set=lambda: False)
            cap = SimpleNamespace(wave=bridge.wave_format(f'wav{bits}'))
            stream = bridge.ArrivalStream(cap, None, gate, trim, 0)
            stream.lease.valid = lambda: True
            stamps, blocks = [], []
            def write(block):
                stamps.append(clock[0])
                blocks.append(block)
            with patch.object(bridge.time, 'monotonic', lambda: clock[0]):
                self.assertTrue(stream.warmup(SimpleNamespace(write=write), 0))
            expected = warmup.deadlines(mode, trim)
            self.assertEqual(len(blocks), len(expected) - 1)
            self.assertEqual(blocks, [cap.wave.noise[i % len(cap.wave.noise)] for i in range(len(blocks))])
            self.assertEqual([round(s, 6) for s in stamps + clock], expected)

    def test_deadlines_preserve_all_pcm_and_requested_trim(self):
        for mode, blocks in [('standard', 260), ('short', 170), ('paired', 200), ('tail', 430)]:
            for trim in (0, 350, 375, 390, 400):
                clock = warmup.deadlines(mode, trim)
                self.assertEqual(len(clock), blocks + 1)
                self.assertEqual(clock[0], 0)
                self.assertAlmostEqual(clock[-1], (10 * blocks + trim) / 1000)
                deltas = [round(1000 * (b - a)) for a, b in zip(clock, clock[1:])]
                self.assertTrue(set(deltas) <= {10, 11, 15})

    def test_gradual_cadence_and_transition(self):
        for trim in range(0, 501, 5):
            offsets = warmup.deadlines('gradual', trim)
            intervals = [(b - a) * 1000 for a, b in zip(offsets, offsets[1:])]
            drain = intervals[80:-20]
            self.assertAlmostEqual(offsets[0], 0)
            self.assertAlmostEqual(offsets[80], .8)
            self.assertTrue(all(abs(ms - 10) < 1e-8 for ms in intervals[:80] + intervals[-20:]))
            self.assertLessEqual(abs(sum(drain) - 2500), 5.000001)
            self.assertTrue(all(abs(ms - (10 + trim / len(drain))) < 1e-8 for ms in drain))
            self.assertAlmostEqual(max(intervals), 10 + trim / len(drain))
            self.assertAlmostEqual(offsets[-1], (10 * len(intervals) + trim) / 1000)
        for trim in (-5, 351, 505):
            with self.assertRaises(ValueError):
                warmup.deadlines('gradual', trim)

    def test_gradual_absolute_writes_and_unchanged_live_bytes(self):
        for bits, trim in [(16, 375), (24, 350)]:
            now = [11.0]
            def wait(seconds):
                now[0] += seconds
                return False
            gate = SimpleNamespace(wait=wait, is_set=lambda: False)
            wave = bridge.wave_format(f'wav{bits}')
            handover = []
            cap = SimpleNamespace(wave=wave, start_live=lambda target: handover.append((now[0], target)),
                                  lock=threading.Lock(), sent=0)
            live = [bytes([v]) * (240 * 2 * bits // 8) for v in (0x11, 0x7f)]
            frames = iter(live + [None])
            written, times = [], []
            def write(block):
                times.append(now[0])
                written.append(block)
                now[0] += .0007  # Write completion must not shift later deadlines.
            with warmup.install(bridge, 'gradual'), patch.object(warmup.time, 'monotonic', lambda: now[0]), \
                    patch.object(bridge, 'emit'):
                stream = bridge.ArrivalStream(cap, None, gate, trim, 0)
                stream.lease.valid = lambda: True
                stream.next_frame = lambda own: next(frames)
                stream.pace(SimpleNamespace(write=write), 0)
            offsets = warmup.deadlines('gradual', trim)
            expected = [wave.noise[k % len(wave.noise)] for k in range(len(offsets) - 1)]
            self.assertEqual(written, expected + live)
            self.assertEqual(len(handover), 1)
            self.assertEqual(handover[0][1], 0)
            self.assertAlmostEqual(handover[0][0], 11 + offsets[-1])
            for observed, due in zip(times, offsets):
                self.assertAlmostEqual(observed, 11 + due)
            self.assertEqual(cap.sent, len(live))

    def test_warmup_stops_after_revocation(self):
        wave = bridge.wave_format('wav24')
        clock = [0.0]
        stop = threading.Event()
        class Gate:
            def wait(self, seconds):
                clock[0] += seconds
                return stop.is_set()
            def is_set(self):
                return stop.is_set()
        writes = []
        with warmup.install(bridge, 'short'), patch.object(warmup.time, 'monotonic', lambda: clock[0]):
            stream = bridge.ArrivalStream(SimpleNamespace(wave=wave), None, Gate(), 375, 0)
            stream.lease.valid = lambda: len(writes) < 3
            self.assertFalse(stream.warmup(SimpleNamespace(write=writes.append), 0))
        self.assertEqual(writes, list(wave.noise[:3]))
