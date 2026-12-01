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
