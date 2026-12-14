"""Production WAV24 and automatic WAV16 recovery through real capture and HTTP."""
import array
import http.client
from pathlib import Path
import struct
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge


class PackedWave(unittest.TestCase):
    def test_fast_wav24_starts_at_confirmed_trim(self):
        self.assertEqual(bridge.initial_buffer("fast", 350, False, "wav24"), (350, 4))
        self.assertEqual(bridge.initial_buffer("adaptive", 350, False, "wav24"), (350, 8))
        self.assertEqual(bridge.initial_buffer("fast", 350, True, "wav24"), (350, 8))

    def test_float_clipping_rounding_and_resolution(self):
        samples = [-2, -1, -3/8388608, 1/8388608, 1.5/8388608,
                   2.5/8388608, 0, float("nan"), 1, float("inf")]
        expected = [-8388608, -8388608, -3, 1, 2, 2, 0, 0, 8388607, 8388607]
        self.assertEqual(bridge.pcm24(array.array("f", samples).tobytes()),
                         b"".join(x.to_bytes(3, "little", signed=True) for x in expected))

    def test_speaker_rejection_exits_before_replaying_unsupported_format(self):
        for failed_action in ["SetAVTransportURI", "Play"]:
            with self.subTest(failed_action=failed_action), tempfile.TemporaryDirectory() as tmp:
                target = Mock()
                uri = "http://example.invalid/stream.wav"
                def control(action, **args):
                    if action == failed_action:
                        raise OSError("Speaker request failed (HTTP 500).")
                    return {"CurrentURI": uri}
                target.av.side_effect = control
                stream = Mock()
                stream.wave.bits = 24
                with patch.object(bridge, "STATE", Path(tmp)), self.assertRaisesRegex(
                        RuntimeError, "Recovery uses 16-bit WAV.*HTTP 500"):
                    bridge.supervise(SimpleNamespace(room="example", recover=False), target, None,
                                     stream, uri, None, threading.Event())
                self.assertEqual(sum(call.args[0] == failed_action
                                     for call in target.av.call_args_list), 1)

    def test_normal_and_recovery_transport(self):
        cases = [("adaptive", False, "wav24", 24), ("adaptive", True, "wav24", 16),
                 ("immediate", False, "wav16", 16), ("immediate", False, "wav24", 24),
                 ("immediate", True, "wav24", 16), ("trial355", False, "wav24", 24),
                 ("music", False, "wav24", 24), ("music-low", False, "wav24", 24),
                 ("music-quick", False, "wav24", 24), ("music-safe", False, "wav24", 24)]
        for profile, recovering, requested, bits in cases:
            with self.subTest(profile=profile, recovering=recovering, requested=requested), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                helper = directory / "synthetic-capture"
                helper.write_text("#!" + sys.executable + "\n" + '''
import struct, sys, time
print('{"message_type":"metadata","data":{"sample_rate":48000,"channels_per_frame":2,"encoding":"pcm_f32le"}}', file=sys.stderr, flush=True)
data = struct.pack("<ff", 65537/8388608, -65539/8388608) * 480
while True:
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    time.sleep(.01)
''')
                helper.chmod(0o700)
                stop = threading.Event()
                length, headers, live, failures = [], [], [], []
                frame_bytes = 2 * bits // 8
                pair = (b"\x01\x00\x01\xfd\xff\xfe" if bits == 24 else
                        struct.pack("<hh", 256, -256))
                def receive(url):
                    parsed = urlsplit(url)
                    try:
                        for method in ["HEAD", "GET"]:
                            conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
                            try:
                                conn.request(method, parsed.path)
                                with conn.getresponse() as response:
                                    if response.status != 200:
                                        raise ValueError(f"{method} returned {response.status}")
                                    length.append(int(response.getheader("Content-Length")))
                                    if method == "GET":
                                        headers.append(response.read(44))
                                        for _ in range(280):
                                            block = response.read(bridge.FRAMES * frame_bytes)
                                            if block == pair * bridge.FRAMES:
                                                live.append(block)
                                                return
                            finally:
                                conn.close()
                    except Exception as exc:
                        failures.append(exc)
                    finally:
                        stop.set()

                class Target:
                    ip = local_ip = "127.0.0.1"
                    uri = didl = ""
                    def verify(self):
                        pass
                    def av(self, action, **args):
                        if action == "SetAVTransportURI":
                            self.uri = args["CurrentURI"]
                            if self.uri:
                                self.didl = args["CurrentURIMetaData"]
                        if action == "Play":
                            self.client = threading.Thread(target=receive, args=(self.uri,))
                            self.client.start()
                        return {"CurrentURI": self.uri, "CurrentTransportState": "PLAYING" if self.uri else "STOPPED"}

                target = Target()
                args = SimpleNamespace(room="example", tap=helper, recover=recovering, format=requested,
                                       profile=profile, trim_ms=350, monitor_local=True,
                                       test_pid=None, seconds=6)
                with patch.object(bridge, "STATE", directory), patch.object(bridge, "emit") as emit:
                    bridge.run(args, target, stop)
                ready = [c.kwargs for c in emit.call_args_list if c.args == ("live_ready",)]
                self.assertEqual([e["format"] for e in ready], [f"wav{bits}"])
                if profile == "immediate" and not recovering:
                    self.assertEqual(ready[0]["step_ms"], 5)
                    self.assertEqual(ready[0]["cushion_ms"], 0)
                    self.assertEqual(ready[0]["trim_ms"], 350)
                elif profile in ("music", "music-low", "music-quick", "music-safe"):
                    expected = {"music": (300, 30), "music-low": (345, 40),
                                "music-quick": (360, 40), "music-safe": (225, 80)}
                    self.assertEqual((ready[0]["trim_ms"], ready[0]["cushion_ms"]), expected[profile])
                    self.assertEqual(ready[0]["quick_start"], profile == "music-quick")
                    self.assertEqual(ready[0]["recovering"], profile == "music-safe")
                elif profile == "trial355":
                    self.assertNotIn("step_ms", ready[0])
                    self.assertEqual((ready[0]["trim_ms"], ready[0]["cushion_ms"]), (355, 80))
                elif recovering:
                    self.assertNotIn("step_ms", ready[0])
                    self.assertEqual((ready[0]["trim_ms"], ready[0]["cushion_ms"]), (350, 80))
                target.client.join(5)
                self.assertFalse(target.client.is_alive())
                self.assertFalse(failures, failures)
                self.assertEqual(len(live), 1)
                fields = struct.unpack("<4sI4s4sIHHIIHH4sI", headers[0])
                self.assertEqual(fields[5:11], (1, 2, 48000, 48000 * frame_bytes, frame_bytes, bits))
                self.assertEqual(length[1], fields[-1] + 44)
                self.assertEqual(length[0], length[1] if bits == 24 else 0)
                self.assertEqual(fields[1], length[1] - 8)
                self.assertEqual(fields[-1] % (480 * frame_bytes), 0)
                descriptor = ElementTree.fromstring(target.didl).find(".//{*}res").get("protocolInfo")
                if bits == 24:
                    self.assertEqual(descriptor, "http-get:*:audio/wav:*")
                else:
                    self.assertIn("DLNA.ORG_PN=WAV", descriptor)
