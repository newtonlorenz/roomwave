"""Independently decode finite fixtures and exercise the real live 5 ms HTTP writer."""
import array
from collections import deque
from dataclasses import replace
import http.client
import io
from pathlib import Path
import struct
import sys
import threading
import time
from types import SimpleNamespace
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine"), str(ROOT / "experiments")]
import bridge
import riff_padding


class PaddingTests(unittest.TestCase):
    def test_external_reader_skips_chunk_and_preserves_every_sample(self):
        base = bridge.wave_format("wav24")
        frames = bridge.FRAMES * 2
        codes = [1, -3, 257, -259, 8388607, -8388608] * (frames // 3)
        samples = array.array("f", (n / 8388608 for n in codes)).tobytes()
        expected = b"".join(n.to_bytes(3, "little", signed=True) for n in codes)
        for size in riff_padding.PAYLOAD_SIZES:
            with self.subTest(size=size):
                fmt = riff_padding.padded_format(replace(base, blocks=2), size)
                self.assertIs(fmt.encode, base.encode)
                self.assertIs(fmt.noise, base.noise)
                self.assertEqual(len(fmt.header), 44 + 8 + size)
                self.assertEqual(fmt.header[36:44], struct.pack("<4sI", b"JUNK", size))
                self.assertEqual(fmt.header[44:44+size], bytes(size))
                blob = fmt.header + fmt.encode(samples)
                self.assertEqual(len(blob), fmt.content_length)
                with wave.open(io.BytesIO(blob), "rb") as decoded:
                    self.assertEqual((decoded.getframerate(), decoded.getnchannels(),
                                      decoded.getsampwidth(), decoded.getnframes()),
                                     (48000, 2, 3, frames))
                    self.assertEqual(decoded.readframes(frames), expected)

    def test_production_header_and_first_live_chunk(self):
        for size in riff_padding.PAYLOAD_SIZES:
            with self.subTest(size=size), riff_padding.install(bridge, size):
                fmt = bridge.wave_format("wav24")
                self.assertEqual(len(bridge.wave_format("wav16").header), 44)
                raw = array.array("f", [1/8388608, -3/8388608] * 240).tobytes()
                chunk = fmt.encode(raw)
                lock = threading.Lock()
                arrival = threading.Condition(lock)
                queue = deque()
                def start_live(reserve):
                    with arrival:
                        queue.append((time.monotonic(), chunk))
                        arrival.notify_all()
                cap = SimpleNamespace(wave=fmt, lock=lock, arrival=arrival, queue=queue,
                                      start_live=start_live, error=None, pump_done=threading.Event(),
                                      live=False, sent=0)
                class FastWarmup(threading.Event):
                    def wait(self, timeout=None):
                        return self.is_set()
                stop = FastWarmup()
                stream = bridge.ArrivalStream(cap, SimpleNamespace(ip="127.0.0.1"), stop, 350, 0)
                self.assertTrue(stream.route.endswith("/stream.wav"))
                server = bridge.RoomServer(("127.0.0.1", 0), bridge.handler_for(stream))
                server.room_ip = "127.0.0.1"
                server.daemon_threads = False
                thread = threading.Thread(target=server.serve_forever,
                                          kwargs={"poll_interval": .01}, daemon=True)
                thread.start()
                try:
                    stream.lease.renew()
                    for method in ["HEAD", "GET"]:
                        conn = http.client.HTTPConnection(*server.server_address, timeout=2)
                        try:
                            conn.request(method, stream.route)
                            response = conn.getresponse()
                            self.assertEqual(response.status, 200)
                            self.assertEqual(response.getheader("Content-Type"), "audio/vnd.wave;codec=1")
                            length = int(response.getheader("Content-Length"))
                            self.assertLess(length, 2**32)
                            self.assertEqual(length, fmt.content_length)
                            if method == "HEAD":
                                self.assertEqual(response.read(), b"")
                                continue
                            header = response.read(len(fmt.header))
                            self.assertEqual(header, fmt.header)
                            self.assertEqual(struct.unpack_from("<I", header, 4)[0] + 8, length)
                            self.assertEqual(struct.unpack_from("<I", header, len(header)-4)[0],
                                             fmt.blocks * 480 * 6)
                            warm = b"".join(fmt.noise[i % len(fmt.noise)]
                                            for i in range(stream.warm_blocks))
                            self.assertEqual(response.read(len(warm)), warm)
                            self.assertEqual(response.read(1440), chunk)
                        finally:
                            conn.close()
                finally:
                    stop.set()
                    with arrival:
                        arrival.notify_all()
                    server.shutdown()
                    server.server_close()
                    thread.join(1)

    def test_rejects_unsupported_size(self):
        with self.assertRaises(ValueError), riff_padding.install(bridge, 0):
            self.fail("Invalid size accepted")
