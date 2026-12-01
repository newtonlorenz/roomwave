"""Byte-level checks for the experimental PCM transports (no speaker required)."""
import array
import collections
import http.client
from pathlib import Path
import struct
import sys
import threading
import time
from types import SimpleNamespace
import unittest

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "experiments"), str(root / "engine")]
import bridge
import pcm_wire


class TestPCMTransport(unittest.TestCase):
    def test_rounding_clipping_and_endianness(self):
        test_values = [-1.25, -1.0, -1/8388608, 0, 1/8388608, 1.5/8388608,
                       2.5/8388608, 8388607/8388608, 1.25, float("nan")]
        expected = [-8388608, -8388608, -1, 0, 1, 2, 2, 8388607, 8388607, 0]
        raw = array.array("f", test_values).tobytes()
        for fmt, order in [("wav24", "little"), ("l24", "big")]:
            seen = []
            with self.subTest(fmt=fmt), pcm_wire.install(bridge, fmt, seen.append):
                self.assertEqual(bridge.pcm16(raw),
                                 b"".join(i.to_bytes(3, order, signed=True) for i in expected))
                self.assertEqual(seen, [raw])

    def test_http_headers_and_payload(self):
        for fmt, order in [("wav24", "little"), ("l24", "big")]:
            with self.subTest(fmt=fmt), pcm_wire.install(bridge, fmt):
                class TrialClock(threading.Event):
                    """Skip sleeps and end after the first actual live block."""
                    blocks = 0

                    def wait(self, timeout=None):
                        self.blocks += 1
                        return self.is_set() or self.blocks > 261

                stop = TrialClock()
                raw = array.array("f", [1/8388608, -3/8388608] * 480).tobytes()
                cap = SimpleNamespace(lock=threading.Lock(), live=False,
                                      queue=collections.deque(), target=8,
                                      start_live=lambda target: None, take=lambda: bridge.pcm16(raw))
                stream = bridge.Stream(cap, SimpleNamespace(ip="127.0.0.1"), stop, 350, 8)
                server = bridge.RoomServer(("127.0.0.1", 0), bridge.handler_for(stream))
                server.room_ip = "127.0.0.1"
                thread = threading.Thread(target=server.serve_forever,
                                          kwargs={"poll_interval": .01}, daemon=True)
                thread.start()
                try:
                    stream.lease.renew()
                    for method in ["HEAD", "GET"]:
                        conn = http.client.HTTPConnection(*server.server_address, timeout=1)
                        try:
                            conn.request(method, stream.route)
                            response = conn.getresponse()
                            self.assertEqual(response.status, 200)
                            size = int(response.getheader("Content-Length"))
                            if method == "HEAD":
                                self.assertEqual(response.read(), b"")
                                head_length = size
                                continue
                            self.assertEqual(size, head_length)
                            if fmt == "wav24":
                                info = struct.unpack("<4sI4s4sIHHIIHH4sI", response.read(44))
                                self.assertEqual(info, (b"RIFF", size-8, b"WAVE", b"fmt ", 16,
                                                        1, 2, 48000, 288000, 6, 24, b"data", size-44))
                                self.assertEqual(response.getheader("Content-Type"), "audio/vnd.wave;codec=1")
                            else:
                                self.assertEqual(response.getheader("Content-Type"), "audio/L24;rate=48000;channels=2")
                            block = response.read(480 * 6)
                            self.assertEqual(block, bridge.NOISE[0])
                            self.assertTrue(any(block))
                            self.assertTrue(all(-1024 <= int.from_bytes(block[i:i+3], order, signed=True)
                                                <= 1024 for i in range(0, len(block), 3)))
                            # Skip the remainder of the 260-block warm-up and read
                            # the first live capture block from this HTTP response.
                            response.read(259 * 480 * 6)
                            pair = (1).to_bytes(3, order, signed=True) + (-3).to_bytes(3, order, signed=True)
                            self.assertEqual(response.read(480 * 6), pair * 480)
                        finally:
                            conn.close()
                finally:
                    stop.set()
                    server.shutdown()
                    server.server_close()
                    thread.join(1)
                    deadline = time.monotonic() + 1
                    while stream.active and time.monotonic() < deadline:
                        time.sleep(.005)
                    self.assertFalse(stream.active)
