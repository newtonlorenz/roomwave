from collections import deque
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "experiments"), str(ROOT / "engine")]
import bridge
import latency
import pacing


class CaptureFixture:
    def __init__(self, blocks):
        self.lock = threading.Lock()
        self.arrival = threading.Condition(self.lock)
        self.queue = deque(blocks)
        self.sent = 0

    def start_live(self, cushion):
        self.target = cushion

    def take(self):
        return self.queue.popleft()


def sample(i):
    return i.to_bytes(2, "little") * (bridge.BLOCK // 2)


def make_stream(cap):
    stream = bridge.Stream(cap, None, threading.Event(), 350, 2)
    stream.lease = SimpleNamespace(valid=lambda: True)
    return stream


class PacingTests(unittest.TestCase):
    def test_ramp_drain_and_live_have_exact_deadlines(self):
        cap = CaptureFixture([sample(10), sample(11), sample(12)])
        stream = make_stream(cap)
        elapsed = [0.]
        writes = []
        def wait(seconds):
            elapsed[0] += seconds
            return False
        stream.stop = SimpleNamespace(wait=wait, is_set=lambda: False)
        writer = SimpleNamespace(write=lambda block: writes.append((elapsed[0], block)))
        with patch.object(pacing.time, "monotonic", lambda: elapsed[0]), patch.object(bridge, "emit"), \
                patch.object(bridge, "SIZE", 423 * bridge.BLOCK):
            pacing.run_pacer(bridge, stream, writer, 0, "ramp")
        self.assertEqual(len(writes), 423)
        self.assertEqual([b for _, b in writes[420:]], [sample(i) for i in [10, 11, 12]])
        self.assertTrue(all(b in bridge.NOISE for _, b in writes[:420]))
        self.assertAlmostEqual(writes[420][0], 4.55)
        self.assertLess(max(writes[i][0] - writes[i - 1][0] for i in range(1, 421)), .0112)
        self.assertAlmostEqual(pacing.startup_time(260, 350, "pull"), 2.95)

    def test_pull_resumes_in_order_after_empty_queue_without_a_placeholder(self):
        cap = CaptureFixture([sample(10), sample(11)])
        stream = make_stream(cap)
        consumed = threading.Event()
        writes = []
        def write(block):
            writes.append((time.monotonic(), block))
            if len(writes) == 2:
                consumed.set()
        def produce():
            if not consumed.wait(1):
                return
            time.sleep(.065)
            with cap.arrival:
                cap.queue.extend(sample(i) for i in range(12, 17))
                cap.arrival.notify_all()
        producer = threading.Thread(target=produce)
        producer.start()
        self.addCleanup(producer.join)
        with patch.object(bridge, "emit") as emit:
            pacing.pull(bridge, stream, SimpleNamespace(write=write), 0, 7)
        self.assertEqual([b for _, b in writes], [sample(i) for i in range(10, 17)])
        self.assertEqual(cap.sent, 7)
        gaps = [b[0] - a[0] for a, b in zip(writes, writes[1:])]
        self.assertGreaterEqual(gaps[1], .05)
        self.assertGreater(min(gaps), .004)
        self.assertGreaterEqual(emit.call_args.kwargs["gaps_over_20ms"], 1)

    def test_revocation_while_waiting_does_not_consume_or_write_audio(self):
        for reason in ("lease", "generation", "stop"):
            with self.subTest(reason=reason):
                cap = CaptureFixture([])
                stream = make_stream(cap)
                writer = Mock()
                with patch.object(bridge, "emit"):
                    sender = threading.Thread(target=pacing.pull, args=(bridge, stream, writer, 0, 1))
                    sender.start()
                    if reason == "lease":
                        stream.lease.valid = lambda: False
                    elif reason == "generation":
                        stream.generation += 1
                    else:
                        stream.stop.set()
                    with cap.arrival:
                        cap.queue.append(sample(10))
                        cap.arrival.notify_all()
                    sender.join(.5)
                self.assertFalse(sender.is_alive())
                writer.write.assert_not_called()
                self.assertEqual(cap.sent, 0)

    def test_capture_driven_http_wav_under_70ms_delivery_stalls(self):
        original_stream, original_capture = bridge.Stream, bridge.Capture
        stats_finished = threading.Event()

        def slow_stats(kind, **fields):
            if kind == "pacing_stats":
                # A slow renderer teardown must complete before trial() returns.
                time.sleep(.1)
                stats_finished.set()

        with pacing.install(bridge, "pull"), patch.object(bridge, "emit", side_effect=slow_stats) as emit:
            result = latency.trial(20, "stall70", 2)
            self.assertTrue(stats_finished.is_set())
        self.assertIs(bridge.Stream, original_stream)
        self.assertIs(bridge.Capture, original_capture)
        self.assertEqual(result["received"], 200)
        # A descheduled capture reader can deliver a burst larger than the
        # bounded queue on a shared runner. Every gap in the measured window
        # must be accounted for by a reported capture overflow.
        self.assertLessEqual(result["missing"], result["dropped"], result)
        for key in ("out_of_order", "placeholders", "underruns"):
            self.assertEqual(result[key], 0, (key, result))
        stats = [c.kwargs for c in emit.call_args_list if c.args == ("pacing_stats",)]
        self.assertEqual(len(stats), 1)
        self.assertGreater(stats[0]["max_write_gap_ms"], 0)


if __name__ == "__main__":
    unittest.main()
