"""Finite-file decoder and live HTTP checks for the experimental AIFF transports."""
import array
import http.client
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "experiments"), str(root / "engine")]
import aiff_wire
import bridge


class AiffTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("afconvert"), "Requires Apple's Core Audio converter")
    def test_core_audio_decodes_low_order_bits_and_channel_order(self):
        for bits in (16, 24):
            with self.subTest(bits=bits), tempfile.TemporaryDirectory() as tmp:
                scale = 1 << (bits - 1)
                codes = [1, -3, scale - 1, -scale, 257, -259] * 160
                floats = array.array("f", (code / scale for code in codes)).tobytes()
                seen = []
                with aiff_wire.install(bridge, f"aiff{bits}", seen.append):
                    fmt = bridge.wave_format()
                    data = fmt.encode(floats)
                self.assertEqual(seen, [floats])
                self.assertEqual(data, b"".join(code.to_bytes(bits // 8, "big", signed=True)
                                                for code in codes))
                source = Path(tmp) / "fixture.aiff"
                source.write_bytes(aiff_wire.header(bits, len(codes) // 2) + data)
                dest = Path(tmp) / "decode.wav"
                subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI{bits}", str(source),
                                str(dest)], check=True, capture_output=True)
                wav = dest.read_bytes()
                i = 12
                chunks = {}
                while i + 8 <= len(wav):
                    key, n = struct.unpack_from("<4sI", wav, i)
                    chunks[key] = wav[i+8:i+8+n]
                    i += 8 + n + (n & 1)
                _, channels, rate, _, _, depth = struct.unpack_from("<HHIIHH", chunks[b"fmt "])
                self.assertEqual((channels, rate, depth), (2, 48000, bits))
                self.assertEqual(chunks[b"data"], b"".join(code.to_bytes(bits // 8, "little", signed=True)
                                                           for code in codes))

    def test_live_http_headers_and_payload(self):
        for bits in (16, 24):
            with self.subTest(bits=bits), aiff_wire.install(bridge, f"aiff{bits}"):
                fmt = bridge.wave_format()
                # Cap the trial immediately after one full live block.
                class TrialClock(threading.Event):
                    count = 0
                    def wait(self, timeout=None):
                        self.count += 1
                        return self.is_set() or self.count > 261

                raw = array.array("f", [1 / (1 << (bits-1)), -3 / (1 << (bits-1))] * 480)
                cap = SimpleNamespace(wave=fmt, lock=threading.Lock(), live=False,
                                      queue=[], target=8, start_live=lambda n: None,
                                      take=lambda: fmt.encode(raw.tobytes()))
                stream = bridge.Stream(cap, SimpleNamespace(ip="127.0.0.1"), TrialClock(), 350, 8)
                descriptor = ElementTree.fromstring(bridge.metadata(stream.route)).find(".//{*}res")
                self.assertEqual(descriptor.get("protocolInfo"), "http-get:*:audio/x-aiff:*")
                self.assertTrue(stream.route.endswith(".aiff"))
                self.assertFalse(stream.allowed("127.0.0.1", stream.route))
                stream.lease.renew()
                server = bridge.RoomServer(("127.0.0.1", 0), bridge.handler_for(stream))
                server.room_ip = "127.0.0.1"
                thread = threading.Thread(target=server.serve_forever,
                                          kwargs={"poll_interval": .01}, daemon=True)
                thread.start()
                try:
                    for method in ["HEAD", "GET"]:
                        conn = http.client.HTTPConnection(*server.server_address, timeout=2)
                        try:
                            conn.request(method, stream.route)
                            r = conn.getresponse()
                            self.assertEqual(r.status, 200)
                            self.assertEqual(r.getheader("Content-Type"), "audio/x-aiff")
                            self.assertEqual(int(r.getheader("Content-Length")), fmt.content_length)
                            if method == "HEAD":
                                self.assertEqual(r.read(), b"")
                                continue
                            header = r.read(54)
                            self.assertEqual(header, fmt.header)
                            self.assertEqual(struct.unpack_from(">I", header, 4)[0] + 8, fmt.content_length)
                            self.assertEqual(struct.unpack_from(">I", header, 22)[0], fmt.blocks * 480)
                            self.assertEqual(struct.unpack_from(">I", header, 42)[0], fmt.content_length - 46)
                            self.assertEqual(r.read(260 * len(fmt.silence))[:len(fmt.silence)], fmt.noise[0])
                            self.assertEqual(r.read(len(fmt.silence)), fmt.encode(raw.tobytes()))
                        finally:
                            conn.close()
                finally:
                    stream.stop.set()
                    server.shutdown()
                    server.server_close()
                    thread.join(1)
