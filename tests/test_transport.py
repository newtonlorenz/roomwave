import array
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge
import rooms


class AudioTests(unittest.TestCase):
    def test_float_pcm_preserves_stereo_and_saturates(self):
        floats = [0, 1, -1, .5, -.5, float("nan"), 2, -2, float("inf")]
        self.assertEqual(list(array.array("h", bridge.pcm16(array.array("f", floats).tobytes()))),
                         [0, 32767, -32768, 16384, -16384, 0, 32767, -32768, 32767])

    def test_all_pcm16_values_survive_float_capture(self):
        codes = array.array("h", range(-32768, 32768))
        samples = array.array("f", (code / 32768 for code in codes))
        self.assertEqual(bridge.pcm16(samples.tobytes()), codes.tobytes())

    def test_fast_profile_reverts_to_standard_cushion_on_recovery(self):
        self.assertEqual(bridge.initial_buffer("fast", 350, False), (400, 4))
        self.assertEqual(bridge.initial_buffer("fast", 350, True), (350, 8))
        self.assertEqual(bridge.initial_buffer("adaptive", 200, False), (200, 8))
        self.assertEqual(bridge.initial_buffer("stable", 350, False), (0, 12))

    def test_wav_description(self):
        header = struct.unpack("<4sI4s4sIHHIIHH4sI", bridge.HEADER)
        self.assertEqual(header[5:11], (1, 2, 48000, 192000, 4, 16))
        self.assertEqual(header[-1], bridge.SIZE)

    def test_session_route_source_and_lease(self):
        stream = bridge.Stream(None, SimpleNamespace(ip="speaker"), threading.Event(), 350, 8)
        self.assertFalse(stream.allowed("speaker", stream.route))
        stream.lease.renew()
        self.assertTrue(stream.allowed("speaker", stream.route))
        self.assertFalse(stream.allowed("other", stream.route))
        self.assertFalse(stream.allowed("speaker", "/"))
        stream.lease.wall_until = time.time() - 1
        self.assertFalse(stream.allowed("speaker", stream.route))
        stream.lease.renew()
        stream.stop.set()
        self.assertFalse(stream.allowed("speaker", stream.route))

    def test_recovery_respects_other_sources(self):
        target = mock.Mock()
        for uri, state, expected in [("radio", "PLAYING", False), ("radio", "STOPPED", False),
                                      ("own", "STOPPED", False), ("own", "PAUSED_PLAYBACK", False), ("own", "PLAYING", True),
                                      ("", "NO_MEDIA_PRESENT", True), ("", "PLAYING", False)]:
            target.av.side_effect = [{"CurrentURI": uri}, {"CurrentTransportState": state}]
            self.assertEqual(bridge.can_recover(target, "own"), expected)

    def test_clean_session_suggests_only_one_increment_for_next_time(self):
        target = mock.Mock()
        target.av.side_effect = lambda action, **_: {
            "GetMediaInfo": {"CurrentURI": "test"}, "GetTransportInfo": {"CurrentTransportState": "PLAYING"}
        }.get(action, {})
        cap = mock.Mock(drops=0, underruns=0)
        stream = mock.Mock(trim=200, active=True, live=True, generation=1, last_write=1000)
        args = SimpleNamespace(room="example", recover=False, seconds=250, profile="adaptive")
        now = iter(range(500))
        stop = mock.Mock()
        stop.wait.return_value = stop.is_set.return_value = False
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bridge, "STATE", Path(tmp)), \
                mock.patch.object(bridge.time, "monotonic", side_effect=lambda: next(now)), \
                mock.patch.object(bridge, "emit") as emit:
            bridge.supervise(args, target, cap, stream, "test", None, stop)
        emit.assert_called_once_with("adaptive_trim", trim_ms=225)
        self.assertEqual(stream.trim, 200)

    def test_fallback_is_bounded_and_preserves_owned_uri(self):
        target = mock.Mock()
        target.av.side_effect = lambda action, **_: {
            "GetMediaInfo": {"CurrentURI": "test"}, "GetTransportInfo": {"CurrentTransportState": "PLAYING"}
        }.get(action, {})
        cap = mock.Mock(drops=0, underruns=0)
        stream = bridge.Stream(cap, target, threading.Event(), 350, 8)
        args = SimpleNamespace(room="example", recover=False, seconds=0, profile="adaptive")
        now = iter(range(200))
        stop = mock.Mock()
        stop.wait.return_value = stop.is_set.return_value = False
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bridge, "STATE", Path(tmp)), \
                mock.patch.object(bridge.time, "monotonic", side_effect=lambda: next(now)), \
                mock.patch.object(bridge, "emit") as emit:
            with self.assertRaisesRegex(RuntimeError, "two recovery attempts"):
                bridge.supervise(args, target, cap, stream, "test", None, stop)
        self.assertEqual(emit.call_args_list, [mock.call("reconnecting", attempt=1, trim_ms=200),
                                              mock.call("reconnecting", attempt=2, trim_ms=0)])
        self.assertEqual(stream.cushion, 16)
        self.assertEqual(sum(call.args[0] == "SetAVTransportURI" for call in target.av.call_args_list), 1)

    def test_topology_change_ends_live_stream_without_controlling_group(self):
        """Use synthetic local capture, an actual HTTP client and a mutable fake renderer."""
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            helper = directory / "synthetic-capture"
            helper.write_text("#!" + sys.executable + "\n" + '''
import sys, time, struct
print('{"message_type":"metadata","data":{"sample_rate":48000,"channels_per_frame":2,"encoding":"pcm_f32le"}}', file=sys.stderr, flush=True)
block = struct.pack("<ff", .5, -.5) * 480
while True:
    sys.stdout.buffer.write(block)
    sys.stdout.buffer.flush()
    time.sleep(.01)
''')
            helper.chmod(0o700)
            target = mock.Mock(ip="127.0.0.1", local_ip="127.0.0.1")
            grouped = threading.Event()
            received = []
            uri = ""
            clients = []

            def verify():
                if grouped.is_set():
                    raise rooms.UnsafeRoom("Grouped")

            def consume(url):
                with urlopen(url, timeout=6) as response:
                    received.append(response.read(44))
                    for _ in range(300):
                        block = response.read(bridge.BLOCK)
                        if block[:4] == struct.pack("<hh", 16384, -16384):
                            grouped.set()
                            break

            def av(action, **kwargs):
                nonlocal uri
                if action == "SetAVTransportURI":
                    uri = kwargs["CurrentURI"]
                if action == "Play":
                    thread = threading.Thread(target=consume, args=(uri,))
                    thread.start()
                    clients.append(thread)
                if action == "GetMediaInfo":
                    return {"CurrentURI": uri}
                if action == "GetTransportInfo":
                    return {"CurrentTransportState": "PLAYING"}
                return {}

            args = SimpleNamespace(room="synthetic", tap=helper, recover=False, profile="adaptive",
                                   trim_ms=350, monitor_local=True, test_pid=None, seconds=6)
            target.av.side_effect = av
            target.verify.side_effect = verify
            with mock.patch.object(bridge, "STATE", directory), mock.patch.object(bridge, "emit"):
                with self.assertRaises(rooms.UnsafeRoom):
                    bridge.run(args, target, threading.Event())
            for client in clients:
                client.join(1)
                self.assertFalse(client.is_alive())
            self.assertEqual(received, [bridge.HEADER])
            self.assertFalse(any(c.args[0] == "Stop" for c in target.av.call_args_list))


if __name__ == "__main__":
    unittest.main()
