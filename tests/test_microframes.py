import array
import contextlib
import http.client
import json
from pathlib import Path
import shlex
import socket
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "experiments"), str(ROOT / "engine")]
import bridge
import microframes


def synthetic_tap(path):
    print(json.dumps({"message_type": "metadata", "data": {"sample_rate": 48000,
          "channels_per_frame": 2, "encoding": "pcm_f32le"}}), file=sys.stderr, flush=True)
    # A non-zero pre-live chunk must be discarded at the live transition.
    sys.stdout.buffer.write(struct.pack("<f", .5) * 480)
    sys.stdout.buffer.flush()
    with socket.socket(socket.AF_UNIX) as source:
        source.connect(path)
        # Fragment across stereo frames and sample boundaries.
        for data in iter(lambda: source.recv(517), b""):
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()


def chunk(bits, index):
    maximum = 1 << (bits - 1)
    values = [0 if index == 0 else ((i * 19337 + index * 257) % (2 * maximum)) - maximum
              for i in range(480)]
    raw = array.array("f", (n / maximum for n in values)).tobytes()
    expected = b"".join(n.to_bytes(bits // 8, "little", signed=True) for n in values)
    return raw, expected


class MicroframeTests(unittest.TestCase):
    def exercise_http(self, bits, reserve_ms=0):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            folder = Path(temp)
            source = stack.enter_context(socket.socket(socket.AF_UNIX))
            source.bind(str(folder / "source"))
            source.listen(1)
            source.settimeout(4)
            tap = folder / "test-capture"
            cmd = [sys.executable, str(Path(__file__).resolve()), "--synthetic-tap", str(folder / "source")]
            tap.write_text("#!/bin/sh\nexec " + " ".join(map(shlex.quote, cmd)) + "\n")
            tap.chmod(0o700)
            live = threading.Event()
            stack.enter_context(microframes.install(bridge, 5, reserve_ms=reserve_ms))
            priming = threading.Event()
            if reserve_ms:
                prime = bridge.Stream.prime
                def announce_prime(stream, own):
                    priming.set()
                    return prime(stream, own)
                stack.enter_context(patch.object(bridge.Stream, "prime", announce_prime))
            # The real acoustic harness wraps the per-depth converter after install.
            encode = getattr(bridge, f"pcm{bits}")
            sizes = []
            def measured(raw):
                sizes.append(len(raw))
                return encode(raw)
            stack.enter_context(patch.object(bridge, f"pcm{bits}", measured))
            def observe(event, **details):
                if event == "live_ready":
                    self.assertEqual((details["step_ms"], details["cushion_ms"]), (5, reserve_ms))
                    self.assertEqual(details["retained_chunks"], reserve_ms // 5)
                    live.set()
            stack.enter_context(patch.object(bridge, "emit", observe))
            cap = bridge.Capture(SimpleNamespace(tap=tap, format=f"wav{bits}", test_pid=None,
                                                 monitor_local=True))
            stack.callback(cap.close)
            self.assertTrue(cap.ready.wait(4))
            client, _ = source.accept()
            stack.enter_context(client)
            stop = threading.Event()
            stream = bridge.Stream(cap, SimpleNamespace(ip="127.0.0.1"), stop, 350, 8)
            server = bridge.RoomServer(("127.0.0.1", 0), bridge.handler_for(stream))
            server.daemon_threads = False
            server.room_ip = "127.0.0.1"
            stack.callback(server.server_close)
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
            stack.callback(server.shutdown)
            def refresh():
                while not stop.wait(.25):
                    stream.lease.renew()
            stream.lease.renew()
            renew = threading.Thread(target=refresh)
            renew.start()
            stack.callback(renew.join)
            stack.callback(stop.set)
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            stack.callback(conn.close)
            conn.request("GET", stream.route)
            response = stack.enter_context(conn.getresponse())
            self.assertEqual(response.status, 200)
            header = struct.unpack("<4sI4s4sIHHIIHH4sI", response.read(44))
            self.assertEqual(header[5:11], (1, 2, 48000, 48000 * (bits // 4), bits // 4, bits))
            self.assertEqual(int(response.getheader("Content-Length")), 44 + header[-1])
            self.assertEqual(header[1], header[-1] + 36)
            warm = b"".join(stream.wave.noise[k % len(stream.wave.noise)] for k in range(stream.warm_blocks))
            self.assertEqual(response.read(len(warm)), warm)
            if reserve_ms:
                # The single original warm-up input is stale. Provide the exact
                # reserve after transition begins and gate all further input.
                self.assertTrue(priming.wait(4))
                initial = [chunk(bits, 100 + i) for i in range(reserve_ms // 5)]
                client.sendall(b"".join(raw for raw, _ in initial))
                expected = b"".join(frame for _, frame in initial)
                self.assertEqual(response.read(len(expected)), expected)
            self.assertTrue(live.wait(4))
            # Wait for one exact 5 ms frame before producing another. A 10 ms
            # aggregator or a deliberate live reservoir would stall this exchange.
            for index in (0, 1):
                raw, expected = chunk(bits, index)
                client.sendall(raw)
                self.assertEqual(response.read(len(expected)), expected)
            # Controlled starvation: producer is gated until after consumers read
            # the preceding frames. Deliver 32 chunks at once, more than the queue.
            batch = [chunk(bits, i) for i in range(2, 34)]
            client.sendall(b"".join(raw for raw, _ in batch))
            expected = b"".join(frame for _, frame in batch)
            self.assertEqual(response.read(len(expected)), expected)
            self.assertEqual((cap.drops, cap.underruns), (0, 0))
            self.assertEqual(set(sizes), {1920})

    def test_wav16_single_frame_and_burst(self):
        self.exercise_http(16)

    def test_wav24_single_frame_and_burst(self):
        self.exercise_http(24)

    def test_wav16_ten_ms_reserve(self):
        self.exercise_http(16, 10)

    def test_wav24_twenty_ms_reserve(self):
        self.exercise_http(24, 20)

    def test_prime_holds_only_latest_fresh_input(self):
        from collections import deque
        for reserve in (10, 20):
            count = reserve // 5
            now = time.monotonic()
            items = [(now - .1, b"stale")] + [(now, bytes([i])) for i in range(count + 3)]
            cap = SimpleNamespace(queue=deque(items), arrival=threading.Condition())
            with microframes.install(bridge, 5, reserve):
                stream = bridge.Stream(cap, None, threading.Event(), 350, 8)
                stream.lease.renew()
                self.assertTrue(stream.prime(0))
                self.assertEqual(list(cap.queue), items[-count:])
                self.assertEqual(cap.target, count)

    def test_no_dequeue_after_revocation(self):
        with microframes.install(bridge, 5):
            for reason in ("generation", "stop", "lease"):
                cap = SimpleNamespace(queue=[b"sample"])
                stream = bridge.Stream(cap, None, threading.Event(), 350, 8)
                stream.lease.renew()
                if reason == "generation":
                    stream.generation += 1
                elif reason == "stop":
                    stream.stop.set()
                else:
                    stream.lease.wall_until = time.time() - 1
                self.assertIsNone(stream.next_frame(0))
                self.assertEqual(cap.queue, [b"sample"])

    def test_genuine_stall_ends_with_bounded_condition_waits(self):
        clock = [0.]
        waits = []
        class Arrival:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                pass
            def wait(self, seconds):
                waits.append(seconds)
                clock[0] += seconds

        cap = SimpleNamespace(queue=[], error=None, arrival=Arrival(), pump_done=threading.Event())
        with microframes.install(bridge, 5), patch.object(microframes.time, "monotonic", lambda: clock[0]):
            stream = bridge.Stream(cap, None, threading.Event(), 350, 8)
            stream.lease.renew()
            self.assertIsNone(stream.next_frame(0))
        self.assertRegex(str(cap.error), "one second")
        self.assertAlmostEqual(sum(waits), 1)
        self.assertLessEqual(len(waits), 21)

    def test_reject_unsupported_chunk_size(self):
        with self.assertRaises(ValueError), microframes.install(bridge, 2.5):
            pass
        with self.assertRaises(ValueError), microframes.install(bridge, 5, 15):
            pass


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--synthetic-tap":
        synthetic_tap(sys.argv[2])
    else:
        unittest.main()
