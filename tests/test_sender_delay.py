"""Measure only successfully submitted captured audio in the active connection."""

from collections import deque
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import os
import struct
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge
from music_reference import MusicReference


class SenderDelayTests(unittest.TestCase):
    def capture(self):
        cap = bridge.Capture.__new__(bridge.Capture)
        cap.wave = bridge.wave_format()
        cap.queue = deque(maxlen=24)
        cap.lock = threading.Lock()
        cap.target = cap.sent = cap.underruns = cap.drops = 0
        cap.live = False
        cap.error = None
        cap.format_seen = threading.Event()
        cap.format_seen.set()
        cap.ready = threading.Event()
        return cap

    def test_pipe_read_timestamp_precedes_conversion_even_for_batch(self):
        cap = self.capture()
        raw = struct.pack("<ff", .2, -.3) * bridge.FRAMES
        cap.proc = SimpleNamespace(stdout=BytesIO(raw * 2))
        clock = [4.]
        def encode(data):
            clock[0] += .003
            return bridge.pcm16(data)
        cap.wave = replace(cap.wave, encode=encode)
        with patch.object(bridge.time, "monotonic", lambda: clock[0]):
            cap.pump()
        self.assertEqual(list(cap.queue), [(4., bridge.pcm16(raw))] * 2)
        self.assertGreater(cap.last_capture, 4.)

    def test_paced_measurement_excludes_warmup_drops_and_generated_filler(self):
        cap = self.capture()
        cap.wave = replace(cap.wave, blocks=264, noise=[bytes(bridge.BLOCK)])
        audio = bytes([41]) * bridge.BLOCK
        cap.queue.extend([(1., b"discarded"), (102.5, audio), (102.55, cap.wave.silence), (102.6, audio)])
        clock = [100.]
        stop = Mock()
        stop.is_set.return_value = False
        def wait(seconds):
            clock[0] += seconds
            return False
        stop.wait.side_effect = wait
        stream = bridge.Stream(cap, None, stop, 0, 3)
        stream.lease.valid = lambda: True
        def write(_):
            clock[0] += .002
        with patch.object(bridge.time, "monotonic", lambda: clock[0]), patch.object(bridge, "emit") as events:
            stream.pace(SimpleNamespace(write=write), stream.generation)
            stream.report_sender_delay()
        self.assertEqual(cap.underruns, 1)
        self.assertEqual(cap.sent, 3)
        report = events.call_args.kwargs
        self.assertEqual(report["samples"], 2)
        self.assertAlmostEqual(report["mean_ms"], 62., places=2)

    def test_rolls_by_completion_time_and_discards_superseded_writes(self):
        stream = bridge.Stream(self.capture(), None, threading.Event(), 0, 0)
        stream.live = True
        stream.generation = 2
        with patch.object(bridge.time, "monotonic", side_effect=[11, 12, 16, 16.9, 17.1, 21.1]), \
                patch.object(bridge, "emit") as events:
            stream.wrote(2, 10.950)
            stream.wrote(1, 10)
            stream.wrote(2, 15.925)
            stream.report_sender_delay()
            stream.wrote(2, None)
            stream.report_sender_delay()
        reports = [call.kwargs for call in events.call_args_list]
        self.assertEqual(reports, [{"generation": 2, "mean_ms": 75., "samples": 1},
                                   {"generation": 2, "mean_ms": None, "samples": 0}])
        self.assertEqual(stream.last_write, 17.1)

    def test_arrival_counts_completed_native_silence_and_excludes_failed_writes(self):
        cap = self.capture()
        cap.arrival = threading.Condition(cap.lock)
        cap.queue.extend([(3.125, b"\0" * 24), (3.13, b"\1" * 24)])
        stream = bridge.ArrivalStream(cap, None, threading.Event(), 0, 0)
        stream.lease.valid = lambda: True
        writer = Mock()
        writer.write.side_effect = [None, BrokenPipeError()]
        with patch.object(bridge.time, "monotonic", return_value=3.25):
            self.assertTrue(stream.write_next(writer, 0))
            with self.assertRaises(BrokenPipeError):
                stream.write_next(writer, 0)
        self.assertEqual(list(stream.sender_delays), [(3.25, .125)])
        self.assertEqual(cap.sent, 1)

    def test_reference_starts_only_for_requested_live_generation(self):
        for generation, live, leased, wanted in [(7, True, True, True), (6, True, True, False),
                                                  (7, False, True, False), (7, True, False, False)]:
            with self.subTest(generation=generation, live=live, leased=leased):
                cap = self.capture()
                stream = bridge.Stream(cap, None, threading.Event(), 0, 0)
                stream.generation, stream.live = generation, live
                stream.lease.valid = lambda: leased
                reader, writer = os.pipe()
                with os.fdopen(reader, "rb") as source, patch.object(MusicReference, "start") as start:
                    with os.fdopen(writer, "wb") as sink:
                        sink.write(b'{"measure_music":9,"generation":7}\n')
                    bridge.handle_volume_input(source.fileno(), None, stream, "test", stream.stop)
                    if wanted:
                        start.assert_called_once_with(9, cap, bridge.emit)
                    else:
                        start.assert_not_called()

    def test_get_replacement_clears_previous_window_and_cancels_measurement(self):
        cap = self.capture()
        cap.music_reference = Mock()
        stream = bridge.Stream(cap, None, threading.Event(), 0, 0)
        stream.live = True
        stream.sender_delays.append((1., .3))
        with patch.object(stream, "pace"), patch.object(bridge, "emit"):
            stream.send(Mock())
        self.assertFalse(stream.sender_delays)
        self.assertGreaterEqual(cap.music_reference.cancel.call_count, 1)
        self.assertFalse(stream.live)


if __name__ == "__main__":
    unittest.main()
