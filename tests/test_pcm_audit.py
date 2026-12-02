"""Pure in-memory checks for the acoustic harness's post-quantisation PCM evidence."""

from dataclasses import replace
from pathlib import Path
import struct
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "experiments"), str(ROOT / "engine")]
import pcm_audit
import bridge
import dejitter


CLEAN = {"underruns": 0, "dropped": 0}
SIZE = pcm_audit.PCMWindows.size


def payload(n):
    return n.to_bytes(3, "little") * 480


def source(audit, pcm, raw_value=.25):
    frames = len(pcm) // 6
    audit.captured(struct.pack("<f", raw_value) * (frames * 2), pcm)


class PCMAuditTests(unittest.TestCase):
    def test_fragmented_and_coalesced_writes_find_exact_converted_capture_slice(self):
        audit = pcm_audit.PCMAudit(False)
        a, b, c, d = (payload(i) for i in range(1, 5))
        source(audit, a + b)
        source(audit, c + d)
        live = b + c
        # Both writes and capture calls deliberately cross canonical window boundaries.
        for part in (live[:3], live[3:1201], live[1201:]):
            audit.wrote(1, part, len(part))
        result = audit.report(CLEAN)
        self.assertEqual(result["status"], "exact_capture_slice")
        self.assertIs(result["contiguous_capture_match"], True)
        self.assertEqual(result["first_matching_capture_offset_frames"], 240)
        self.assertEqual((result["capture_chunks"], result["live_chunks"]), (2, 3))

    def test_altered_skipped_swapped_or_repeated_nonidentical_windows_fail(self):
        for sequence in ((1, 2, 4), (1, 4), (1, 3, 2), (1, 2, 2), (1, 255, 3)):
            audit = pcm_audit.PCMAudit(False)
            for i in range(1, 5):
                source(audit, payload(i))
            sent = b"".join(payload(n) for n in sequence)
            audit.wrote(3, sent, len(sent))
            result = audit.report(CLEAN)
            self.assertIs(result["contiguous_capture_match"], False)
            self.assertEqual(result["status"], "different_payload")

    def test_native_idle_keepalive_is_classified_separately_from_byte_identity(self):
        fmt = bridge.wave_format("wav24")
        true_zero = bytes(bridge.CAPTURE_BYTES)
        quiet = struct.pack("<f", 2 ** -30) * (bridge.FRAMES * 2)
        for raw, known, stats, expected in ((true_zero, True, CLEAN, "intentional_idle_keepalive"),
                                             (quiet, True, CLEAN, "different_payload"),
                                             (true_zero, False, CLEAN, "different_payload"),
                                             (true_zero, True, {"underruns": 1, "dropped": 0},
                                              "unverified_keepalive_origin")):
            audit = pcm_audit.PCMAudit(True)
            for i in (1, None, 2):
                block = fmt.encode(raw) if i is None else payload(i)
                source_raw = raw if i is None else struct.pack("<f", .1) * 480
                audit.captured(source_raw, block)
                actual = fmt.noise[0] if i is None else block
                audit.wrote(1, actual, len(actual), known_keepalive=i is None and known)
            result = audit.report(stats)
            self.assertFalse(result["contiguous_capture_match"])
            self.assertEqual(result["status"], expected)

    def test_original_standard_pcm_sender_replaces_only_a_true_native_zero_block(self):
        fmt = replace(bridge.wave_format("wav24"), blocks=263)
        zero = bytes(bridge.CAPTURE_BYTES)
        sub_lsb = struct.pack("<f", 2 ** -30) * 960
        programme = struct.pack("<ff", .25, -.25) * 480
        audit = pcm_audit.PCMAudit(True)
        selected = []
        for raw in (zero, sub_lsb, programme):
            pcm = fmt.capture_block(raw)
            audit.captured(raw, pcm)
            selected.append(pcm)
        cap = SimpleNamespace(wave=fmt, lock=threading.Lock(), target=8, queue=[],
                              start_live=lambda *_: None, take=lambda: selected.pop(0))
        virtual = [7.]
        def wait(seconds):
            virtual[0] += seconds
            return False
        stop = SimpleNamespace(is_set=lambda: False, wait=wait)
        stream = bridge.Stream(cap, None, stop, 350, 8)
        sink = pcm_audit.TimedPayloadWriter(stream, 0, SimpleNamespace(write=len), audit, lambda *_: None)
        with patch.object(bridge.time, "monotonic", lambda: virtual[0]), \
                patch.object(stream.lease, "valid", return_value=True), patch.object(bridge, "emit"):
            stream.pace(sink, 0)
        result = audit.report(CLEAN)
        self.assertEqual(result["live_chunks"], 3)
        self.assertEqual(result["live_bytes"], 6 * SIZE)
        self.assertEqual(result["keepalive_bytes"], 2 * SIZE)
        self.assertEqual(result["status"], "intentional_idle_keepalive")
        self.assertFalse(result["contiguous_capture_match"])
        self.assertTrue(result["matches_transport_policy"])

    def test_incomplete_windows_and_unknown_write_counts_are_unverified(self):
        for length, returned in [(SIZE - 6, SIZE - 6), (SIZE, SIZE - 1), (SIZE, None)]:
            audit = pcm_audit.PCMAudit(False)
            block = payload(2)
            source(audit, block)
            audit.wrote(1, block[:length], returned)
            result = audit.report(CLEAN)
            self.assertIsNone(result["contiguous_capture_match"])
            self.assertEqual(result["status"], "incomplete_payload")

    def test_reconnections_do_not_create_a_single_continuity_claim(self):
        audit = pcm_audit.PCMAudit(False)
        for n in range(1, 5):
            source(audit, payload(n))
        for generation in (1, 3):
            audit.wrote(generation, payload(generation), SIZE)
        result = audit.report(CLEAN)
        self.assertIsNone(result["contiguous_capture_match"])
        self.assertEqual(result["status"], "multiple_live_connections")
        self.assertEqual([s["first_matching_capture_offset_frames"] for s in result["connections"]], [0, 480])

    def test_deadline_sender_observed_at_socket_write_not_before_wait(self):
        now = [31.]
        writes, seen = [], []
        audit = pcm_audit.PCMAudit(False)
        def wait(seconds):
            now[0] += seconds
            return False
        stream = SimpleNamespace(live=False, generation=4, permitted=lambda own: own == 4,
                                 cap=SimpleNamespace(lock=threading.Lock(), queue=[], last_capture=now[0]),
                                 stop=SimpleNamespace(wait=wait))
        def actual(block):
            writes.append(block)
            # Finish the live write after the connection starts tearing down.
            if stream.live:
                stream.live = False
            now[0] += .0005
            return len(block)
        timed = pcm_audit.TimedPayloadWriter(stream, 4, SimpleNamespace(write=actual), audit,
                                           lambda block, stamp: seen.append((block, stamp)))
        clocked = dejitter.ClockedWriter(stream, timed, 4, dejitter.SourceClock(5))
        with patch.object(dejitter.time, "monotonic", lambda: now[0]), \
                patch.object(pcm_audit.time, "monotonic_ns", lambda: round(now[0] * 1e9)):
            clocked.write(b"only the startup writer sees this")
            stream.cap.last_capture = now[0]
            stream.live = True
            block = payload(1)
            source(audit, block)
            clocked.write(block)
        self.assertEqual(writes, [b"only the startup writer sees this", block])
        self.assertEqual(len(seen), 1)
        self.assertAlmostEqual(seen[0][1], 31006.)
        self.assertEqual(audit.report(CLEAN)["status"], "exact_capture_slice")

    def test_keepalive_requires_the_native_senders_object_and_successful_write(self):
        fmt = bridge.wave_format("wav24")
        def run(block, fail=False):
            audit = pcm_audit.PCMAudit(True)
            source(audit, fmt.silence, 0)
            stream = SimpleNamespace(live=True, generation=1, wave=fmt)
            def actual(data):
                if fail:
                    raise BrokenPipeError()
                return len(data)
            timed = pcm_audit.TimedPayloadWriter(stream, 1, SimpleNamespace(write=actual),
                                               audit, lambda *_: None)
            if fail:
                with self.assertRaises(BrokenPipeError):
                    timed.write(block)
            else:
                timed.write(block)
            return audit.report(CLEAN)["status"]
        self.assertEqual(run(fmt.noise[0]), "intentional_idle_keepalive")
        self.assertEqual(run(memoryview(fmt.noise[0]).tobytes()), "different_payload")
        self.assertEqual(run(fmt.noise[0], fail=True), "incomplete_payload")


if __name__ == "__main__":
    unittest.main()
