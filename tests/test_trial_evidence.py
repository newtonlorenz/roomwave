from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments"))
import acoustic


class TrialEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.result = dict(expected=8, captured=8, heard=8, delays_ms=[118]*8, complete=True,
                           pulse_quality=dict(continuous=8, interrupted=0, unverified=0), wire_markers=8,
                           stages=dict(write_to_microphone_ms=[117]*8), pcm_integrity={})

    def test_strict_check_catches_extra_missing_and_interrupted_without_mutating_legacy(self):
        for patch_fields in ({"heard": 9}, {"pulse_quality": dict(continuous=7, interrupted=1, unverified=0)},
                             {"wire_markers": 7}, {"stages": {}}, {"startup_probe": True}):
            row = self.result | patch_fields
            self.assertFalse(acoustic.single_run_evidence(row, wire_timing=True)["passed"])
            self.assertTrue(row["complete"])
        self.assertTrue(acoustic.single_run_evidence(self.result | {"envelope_audit": {"unverified": 8}},
                                                     wire_timing=True)["passed"])

    def test_distinct_transport_policy_and_file_coverage(self):
        row = self.result | {"pcm_integrity": dict(status="intentional_idle_keepalive", matches_transport_policy=True,
                                                   contiguous_capture_match=False)}
        self.assertTrue(acoustic.single_run_evidence(row, pcm_requested=True)["passed"])
        self.assertFalse(acoustic.single_run_evidence(self.result, pcm_requested=True)["passed"])
        row["source_pcm"] = dict(status="exact_compared_span", compared_frames=400, live_frames=480,
                                 unverified_wire_frames=80)
        report = acoustic.single_run_evidence(row, pcm_requested=True, source_requested=True)
        self.assertTrue(report["checks"]["generated_file_matches_compared_span"])
        self.assertFalse(report["checks"]["all_live_source_frames_compared"])
        row["source_pcm"].update(compared_frames=480, unverified_wire_frames=0)
        self.assertTrue(acoustic.single_run_evidence(row, source_requested=True)["passed"])
        row["source_pcm"]["status"] = "different_pcm"
        self.assertFalse(acoustic.single_run_evidence(row, source_requested=True)["passed"])

    def test_capture_cleanup_order_both_senders(self):
        for immediate, name in ((True, "ArrivalCapture"), (False, "Capture")):
            order = []
            class Capture:
                def close(self):
                    order.append("tap")
            engine = SimpleNamespace(Capture=Capture, ArrivalCapture=Capture)
            with patch.object(acoustic, "close_child", side_effect=lambda _: order.append("player")):
                with self.assertRaises(RuntimeError):
                    with acoustic.stop_player_before_tap_release(engine, object(), immediate):
                        cap = getattr(engine, name)()
                        try:
                            raise RuntimeError("interrupted")
                        finally:
                            cap.close()
            self.assertEqual(order, ["player", "tap"])
            self.assertIs(getattr(engine, name), Capture)

    def test_warmup_fails_before_room_lookup_and_cli_reports_error(self):
        for mode in ("paired", "tail"):
            args = SimpleNamespace(microframes=True, warmup=mode, trim_ms=500)
            with patch.object(acoustic.rooms, "resolve") as room:
                with self.assertRaises(ValueError):
                    acoustic.measure(args)
                room.assert_not_called()
            proc = subprocess.run([sys.executable, str(ROOT/"experiments/acoustic.py"), "--room", "fixture",
                "--tap", "fixture", "--meter", "fixture", "--microframes", "--warmup", mode,
                "--trim-ms", "500"], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Unsupported trim", proc.stderr)
