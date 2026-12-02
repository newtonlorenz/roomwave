"""The paced music sender waits for real input and yields safely on timeout."""

import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge


class ShortBuffer(unittest.TestCase):
    def run_stream(self, wait_for_input, wait=None):
        cap = Mock(lock=threading.Lock(), wave=replace(bridge.wave_format(), blocks=262))
        cap.queue = []
        cap.target = 4
        cap.error = None
        cap.take.return_value = b"music"
        stop = Mock()
        stop.wait.return_value = stop.is_set.return_value = False
        if wait is not None:
            stop.wait.side_effect = wait
        stream = bridge.Stream(cap, None, stop, 225, 4)
        stream.short_buffer = True
        stream.lease.valid = lambda: True
        cap.wait_for_input.side_effect = lambda t: wait_for_input(stream, t)
        writer = Mock()
        with patch.object(bridge, "emit"):
            stream.pace(writer, stream.generation)
        return cap, writer

    def test_long_capture_stall_ends_session_before_writing_filler(self):
        def late(stream, timeout):
            self.assertEqual(timeout, .060)
            return False
        cap, writer = self.run_stream(late)
        self.assertIsInstance(cap.error, RuntimeError)
        self.assertEqual(writer.write.call_count, 260)
        cap.take.assert_not_called()

    def test_supervisor_can_release_a_playing_renderer_before_http_eof(self):
        target = Mock()
        connected = True
        target.av.side_effect = lambda action, **_: {
            "GetMediaInfo": {"CurrentURI": "owned"},
            "GetTransportInfo": {"CurrentTransportState": "PLAYING" if connected else "STOPPED"}
        }.get(action, {})
        def supervisor(seconds):
            if seconds == 2:
                bridge.release_failed_source(target, "owned", played=True)
            return False
        self.run_stream(lambda stream, timeout: False, wait=supervisor)
        connected = False
        target.av.assert_any_call("SetAVTransportURI", CurrentURI="", CurrentURIMetaData="")

    def test_replaced_connection_cannot_poison_new_capture(self):
        def replace_while_waiting(stream, timeout):
            stream.generation += 1
            return False
        cap, writer = self.run_stream(replace_while_waiting)
        self.assertIsNone(cap.error)
        cap.take.assert_not_called()

    def test_late_live_block_is_written_once(self):
        cap, writer = self.run_stream(lambda stream, timeout: True)
        self.assertEqual(cap.take.call_count, 2)
        self.assertEqual([x.args[0] for x in writer.write.call_args_list[-2:]], [b"music", b"music"])
