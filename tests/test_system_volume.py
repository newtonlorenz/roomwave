"""The app's private control channel and speaker ownership gates."""

import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge
import rooms


class SystemVolumeTests(unittest.TestCase):
    def test_pipe_combines_changes_and_exits_on_eof(self):
        reader, writer = os.pipe()
        try:
            os.write(writer, b'{"delta":-4}\n{"delta":70,"mute":true}\n{"delta":70}\n'
                     b'{"delta":0,"mute":false}\n{"delta":true}\n[]\nmalformed\n')
        finally:
            os.close(writer)
        stop = threading.Event()
        stream = SimpleNamespace(live=True, generation=2, lease=SimpleNamespace(valid=lambda: True))
        calls = []

        def adjust(url, still_live, delta, mute):
            self.assertTrue(still_live())
            stream.generation += 1
            self.assertFalse(still_live())
            calls.append((url, delta, mute))
            return {"volume": 45}

        try:
            with patch.object(bridge, "emit") as emit:
                bridge.handle_volume_input(reader, SimpleNamespace(adjust_playback_volume=adjust), stream,
                                           "owned-stream", stop)
                emit.assert_called_once_with("system_volume", volume=45)
        finally:
            os.close(reader)
        self.assertEqual(calls, [("owned-stream", 100, False)])

    def test_only_live_owned_verified_room_receives_relative_volume_and_mute(self):
        target = rooms.Target("room", "peer", "local", "Room")
        for uri, state, live, action_count in (
            ("owned-stream", "PLAYING", True, 2),
            ("other-track", "PLAYING", True, 0),
            ("owned-stream", "PAUSED_PLAYBACK", True, 0),
            ("owned-stream", "PLAYING", False, 0),
        ):
            with self.subTest(uri=uri, state=state, live=live), patch.object(rooms.Target, "verify") as verify, \
                    patch.object(rooms.Target, "av", side_effect=lambda action: (
                        {"CurrentURI": uri} if action == "GetMediaInfo" else {"CurrentTransportState": state})), \
                    patch.object(rooms.Target, "_rendering", return_value={"NewVolume": "17"}) as render:
                result = target.adjust_playback_volume("owned-stream", lambda: live, -5, True)
                self.assertEqual(render.call_count, action_count)
                if action_count:
                    self.assertEqual(verify.call_count, 2)
                    self.assertEqual([call.args for call in render.call_args_list], [("SetMute",), ("SetRelativeVolume",)])
                    self.assertEqual(render.call_args.kwargs, {"Adjustment": -5})
                    self.assertEqual(result["volume"], 17)

    def test_group_change_prevents_volume_mutation(self):
        target = rooms.Target("room", "peer", "local", "Room")
        with patch.object(rooms.Target, "verify", side_effect=rooms.UnsafeRoom("Grouped")), \
                patch.object(rooms.Target, "_rendering") as render:
            with self.assertRaises(rooms.UnsafeRoom):
                target.adjust_playback_volume("owned-stream", lambda: True, 1, None)
            render.assert_not_called()

    def test_reads_sonos_master_mute_independently_of_mac_gain(self):
        target = rooms.Target("room", "peer", "local", "Room")
        for value, expected in (("1", True), ("true", True), ("0", False), ("False", False),
                                ("", None), ("unexpected", None)):
            with self.subTest(value=value), patch.object(rooms, "soap", return_value={"CurrentMute": value}) as soap:
                self.assertIs(target.read_mute(), expected)
                soap.assert_called_once_with("peer", "RenderingControl", "/MediaRenderer/RenderingControl/Control",
                                             "GetMute", InstanceID=0, Channel="Master")
        for error in (OSError("timeout"), rooms.UnsafeRoom("invalid response")):
            with patch.object(rooms.Target, "_rendering", side_effect=error):
                self.assertIsNone(target.read_mute())

    def test_live_mute_samples_do_not_cross_ownership_or_stream_changes(self):
        for case in ("live", "stopped", "expired", "reconnected", "unknown"):
            stream = SimpleNamespace(live=case != "stopped", generation=3,
                                     lease=SimpleNamespace(valid=lambda: case != "expired"))
            stop = threading.Event()

            def sample():
                if case == "reconnected":
                    stream.generation += 1
                return None if case == "unknown" else True

            with self.subTest(case=case), patch.object(bridge, "emit") as emit, \
                    patch.object(stop, "wait", side_effect=lambda delay: stop.set()), \
                    patch.object(rooms.Target, "read_mute", side_effect=sample) as read:
                bridge.monitor_room_mute(rooms.Target("room", "peer", "local", "Room"), stream, stop)
                if case in ("stopped", "expired"):
                    read.assert_not_called()
                if case in ("live", "unknown"):
                    emit.assert_called_once_with("room_mute", generation=3, muted=None if case == "unknown" else True)
                else:
                    emit.assert_not_called()
