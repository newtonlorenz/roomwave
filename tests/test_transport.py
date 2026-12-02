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
        self.assertEqual(bridge.initial_buffer("fast", 350, False), (350, 4))
        self.assertEqual(bridge.initial_buffer("fast", 350, True), (350, 8))
        self.assertEqual(bridge.initial_buffer("adaptive", 200, False), (200, 8))
        self.assertEqual(bridge.initial_buffer("stable", 350, False), (0, 12))

    def test_shorter_profiles_respect_room_trim_at_either_depth(self):
        for fmt in ("wav16", "wav24"):
            for trim in (0, 175, 225, 350):
                self.assertEqual(bridge.initial_buffer("fast", trim, False, fmt), (trim, 4))
                self.assertEqual(bridge.initial_buffer("immediate", trim, False, fmt), (trim, 0))

    def test_trial_uses_lab_trim_and_paced_buffer_only_for_manual_wav24(self):
        self.assertEqual(bridge.initial_buffer("trial355", 225, False, "wav24"), (355, 8))
        with self.assertRaises(bridge.ConfigurationError):
            bridge.initial_buffer("trial355", 225, False, "wav16")
        self.assertTrue(bridge.requires_idle_source(SimpleNamespace(profile="trial355", recover=False)))
        self.assertFalse(bridge.requires_idle_source(SimpleNamespace(profile="adaptive", recover=False)))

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
            target.av.side_effect = [{"CurrentURI": uri}, {"CurrentTransportState": state}] * 2
            self.assertEqual(bridge.can_recover(target, "own"), expected)

    def test_recovery_refuses_a_source_that_changes_between_reads(self):
        target = mock.Mock()
        target.av.side_effect = [{"CurrentURI": ""}, {"CurrentTransportState": "STOPPED"},
                                 {"CurrentURI": "radio"}, {"CurrentTransportState": "PLAYING"}]
        self.assertFalse(bridge.can_recover(target, "previous"))

    def test_login_connection_leaves_an_existing_source_alone_before_capture(self):
        target = mock.Mock()
        target.av.side_effect = [{"CurrentURI": "radio"}, {"CurrentTransportState": "PLAYING"}]
        args = SimpleNamespace(room="example", recover=False, auto_connect=True)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(bridge, "STATE", Path(folder)), \
                mock.patch.object(bridge, "Capture") as capture:
            with self.assertRaises(bridge.SourceChanged):
                bridge.run(args, target, threading.Event())
            capture.assert_not_called()
        self.assertEqual([call.args[0] for call in target.av.call_args_list],
                         ["GetMediaInfo", "GetTransportInfo"])

    def test_login_connection_rechecks_ownership_after_capture_opens(self):
        target = mock.Mock()
        target.av.side_effect = [{"CurrentURI": ""}, {"CurrentTransportState": "STOPPED"},
                                 {"CurrentURI": "radio"}, {"CurrentTransportState": "PLAYING"}]
        args = SimpleNamespace(room="example", recover=False, auto_connect=True, profile="adaptive")
        stream = mock.Mock()
        stream.wave.bits = 16
        with self.assertRaises(bridge.SourceChanged):
            bridge.supervise(args, target, mock.Mock(), stream, "candidate", None, threading.Event())
        self.assertEqual([call.args[0] for call in target.av.call_args_list],
                         ["GetMediaInfo", "GetTransportInfo", "GetMediaInfo", "GetTransportInfo"])

    def test_transient_live_failure_reconciles_pause_stop_and_source_before_cleanup(self):
        class Target:
            ip = local_ip = "127.0.0.1"
            uri = ""
            state = "STOPPED"
            failing = False

            def __init__(self, scenario):
                self.scenario = scenario
                self.writes = []
                self.state_reads = 0

            def verify(self):
                if self.failing and self.scenario == "offline":
                    raise OSError("Unreachable")
                if self.failing and self.scenario == "grouped":
                    raise rooms.UnsafeRoom("Grouped")

            def av(self, action, **values):
                if action == "SetAVTransportURI":
                    self.uri = values["CurrentURI"]
                    self.writes.append("set" if self.uri else "clear")
                elif action == "Play":
                    self.state = "PLAYING"
                    self.writes.append("play")
                elif action == "Stop":
                    self.state = "STOPPED"
                    self.writes.append("stop")
                elif action == "GetMediaInfo":
                    return {"CurrentURI": self.uri}
                elif action == "GetTransportInfo":
                    if self.failing:
                        self.state_reads += 1
                        if self.scenario == "late-pause" and self.state_reads == 2:
                            self.state = "PAUSED_PLAYBACK"
                        if self.scenario == "late-takeover" and self.state_reads == 2:
                            self.uri = "radio"
                    return {"CurrentTransportState": self.state}
                return {}

        scenarios = [("paused", bridge.SpeakerStopped), ("stopped", bridge.SpeakerStopped),
                     ("cleared", bridge.SourceChanged), ("replaced", bridge.SourceChanged),
                     ("late-pause", bridge.SpeakerStopped), ("late-takeover", bridge.SourceChanged),
                     ("transitioning", bridge.SourceChanged), ("grouped", rooms.UnsafeRoom),
                     ("offline", RuntimeError), ("active", RuntimeError),
                     ("startup-rejected", RuntimeError), ("disconnect", None)]
        for scenario, expected in scenarios:
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                target = Target(scenario)
                stop = threading.Event()
                cap = mock.Mock(drops=0, underruns=0)
                cap.ready.wait.return_value = True
                stream = bridge.Stream(cap, target, stop, 350, 8)
                def simultaneous_failure():
                    if scenario == "disconnect":
                        stop.set()
                        return
                    # Simulate the HTTP worker having already unwound: live is
                    # false but a successful live connection has been latched.
                    stream.played = scenario != "startup-rejected"
                    target.failing = True
                    target.state = {"paused": "PAUSED_PLAYBACK", "stopped": "STOPPED",
                                    "startup-rejected": "STOPPED", "transitioning": "TRANSITIONING"
                                    }.get(scenario, "PLAYING")
                    if scenario in {"cleared", "replaced"}:
                        target.uri = "" if scenario == "cleared" else "radio"
                    raise RuntimeError("Capture failed")
                cap.check.side_effect = simultaneous_failure
                args = SimpleNamespace(room="example", recover=False, profile="adaptive",
                                       trim_ms=350, seconds=0)
                with mock.patch.object(bridge, "STATE", Path(tmp)), \
                        mock.patch.object(bridge, "Capture", return_value=cap), \
                        mock.patch.object(bridge, "Stream", return_value=stream):
                    if expected:
                        with self.assertRaises(expected):
                            bridge.run(args, target, stop)
                    else:
                        bridge.run(args, target, stop)
                writes = ["set", "play"]
                if scenario in {"active", "startup-rejected"}:
                    writes += ["clear"]
                elif scenario == "disconnect":
                    writes += ["stop", "clear"]
                self.assertEqual(target.writes, writes)
                if scenario == "offline":
                    self.assertTrue((Path(tmp) / "last-session.json").exists())
                if expected and issubclass(expected, bridge.SourceChanged):
                    self.assertFalse((Path(tmp) / "last-session.json").exists())

    def test_clean_sender_does_not_increase_speaker_trim(self):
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
        emit.assert_not_called()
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

    def test_immediate_falls_back_via_fresh_session_only(self):
        target = mock.Mock()
        target.av.side_effect = lambda action, **_: {
            "GetMediaInfo": {"CurrentURI": "test"}, "GetTransportInfo": {"CurrentTransportState": "PLAYING"}
        }.get(action, {})
        cap = mock.Mock(drops=3, underruns=0)
        stream = bridge.ArrivalStream(cap, target, threading.Event(), 375, 0)
        args = SimpleNamespace(room="example", recover=False, seconds=0, profile="immediate")
        stop = mock.Mock()
        stop.wait.return_value = stop.is_set.return_value = False
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bridge, "STATE", Path(tmp)):
            with self.assertRaisesRegex(RuntimeError, "Recovery uses adaptive 16-bit WAV"):
                bridge.supervise(args, target, cap, stream, "test", None, stop)
        self.assertEqual(sum(call.args[0] == "Play" for call in target.av.call_args_list), 1)
        self.assertEqual(bridge.initial_buffer("immediate", 200, True, "wav24"), (200, 8))
        stream.played = True
        stream.lease.renew()
        writer = mock.Mock()
        stream.pace(writer, stream.generation)
        self.assertRegex(str(cap.error), "reopened")
        writer.write.assert_not_called()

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
