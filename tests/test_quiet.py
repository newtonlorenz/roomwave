"""Sparse keepalive shape, WAV-only installation and the production writer branch."""

import array
import collections
import pathlib
import sys
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine"), str(ROOT / "experiments")]
import bridge
import quiet


class QuietKeepalive(unittest.TestCase):
    def test_exact_balance_continuity_and_spectrum(self):
        table = quiet.blocks(bridge.FRAMES)
        self.assertEqual(table, quiet.blocks(bridge.FRAMES))
        for block in table:
            samples = array.array("h", block)
            left, right = samples[::2], samples[1::2]
            self.assertEqual(len(left), 480)
            self.assertEqual(left.count(1), 1)
            self.assertEqual(left.count(-1), 1)
            self.assertEqual(left.count(0), 478)
            self.assertEqual(abs(left.index(1) - left.index(-1)), 1)
            self.assertTrue(all(l == -r for l, r in zip(left, right)))
        outcome = quiet.measure(table, bridge.RATE)
        self.assertIsNone(outcome["mono_average_rms_dbfs"])
        self.assertEqual(outcome["max_block_boundary_step_lsb"], 0)
        self.assertLess(outcome["longest_zero_run_ms"], 14)
        self.assertLess(outcome["below_1khz_percent"], .02)
        self.assertGreater(outcome["at_or_above_12khz_percent"], 80)
        self.assertAlmostEqual(outcome["rms_dbfs"], -114.1111, places=3)

    def test_install_restores_table_even_on_failure_and_rejects_non_wave(self):
        original = bridge.NOISE
        with self.assertRaises(RuntimeError), quiet.install(bridge):
            self.assertIsNot(bridge.NOISE, original)
            raise RuntimeError("Simulated interrupted session")
        self.assertIs(bridge.NOISE, original)
        with patch.object(bridge, "HEADER", b""), self.assertRaises(ValueError), quiet.install(bridge):
            self.fail("Invalid format must be rejected before activation")

    def test_pacer_forwards_quiet_nonzero_audio_byte_for_byte(self):
        # Even one LSB in one channel disqualifies the whole 10 ms block from substitution.
        left_only = b"\x01\x00" + bytes(bridge.BLOCK - 2)
        right_only = bytes(bridge.BLOCK - 2) + b"\xff\xff"
        cap = Mock(lock=threading.Lock(), target=8, queue=collections.deque())
        cap.take.side_effect = [left_only, bridge.SILENCE, right_only]
        stop = Mock()
        stop.wait.return_value = stop.is_set.return_value = False
        stream = bridge.Stream(cap, None, stop, 0, 8)
        stream.lease = Mock()
        stream.lease.valid.return_value = True
        writer = Mock()
        with quiet.install(bridge), patch.object(bridge, "SIZE", 263 * bridge.BLOCK), patch.object(bridge, "emit"):
            stream.pace(writer, stream.generation)
            blocks = [c.args[0] for c in writer.write.call_args_list]
            self.assertEqual(blocks[:260], [bridge.NOISE[k % len(bridge.NOISE)] for k in range(260)])
            self.assertEqual(blocks[260:], [left_only, bridge.NOISE[261 % len(bridge.NOISE)], right_only])

    def test_live_zero_keeps_warmup_and_nonzero_capture(self):
        real_audio = bytes(bytearray(bridge.NOISE[261 % len(bridge.NOISE)]))
        cap = Mock(lock=threading.Lock(), target=8, queue=collections.deque())
        cap.take.side_effect = [bridge.SILENCE, real_audio]
        stop = Mock()
        stop.wait.return_value = stop.is_set.return_value = False
        with quiet.live_zero(bridge), patch.object(bridge, "SIZE", 262 * bridge.BLOCK), patch.object(bridge, "emit"):
            stream = bridge.Stream(cap, None, stop, 0, 8)
            stream.lease = Mock()
            stream.lease.valid.return_value = True
            writer = Mock()
            stream.pace(writer, stream.generation)
        blocks = [call.args[0] for call in writer.write.call_args_list]
        self.assertEqual(blocks[:260], [bridge.NOISE[k % len(bridge.NOISE)] for k in range(260)])
        self.assertEqual(blocks[260:], [bridge.SILENCE, real_audio])


if __name__ == "__main__":
    unittest.main()
