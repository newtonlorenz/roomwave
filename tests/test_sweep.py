"""Generate a known 170 ms room delay with reflection, noise and no hardware."""
import io
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments"))
import acoustic
import music_probe


class SweepTests(unittest.TestCase):
    def test_refuse_an_old_meter_before_playing(self):
        with patch.object(acoustic.subprocess, "Popen") as run:
            run.return_value.stdout = io.StringIO('{"event":"microphone_ready","rate":48000}\n')
            with self.assertRaisesRegex(RuntimeError, "Sweep timing"), acoustic.meter_events(
                    "meter", 8, False, [], [], [], [], sweep=True):
                self.fail("Legacy detector opened for sweep timing")
            self.assertIn('--sweep', run.call_args.args[0])

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "macOS Swift compiler required")
    def test_chirps_and_negative_control(self):
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            main = temp / "main.swift"
            shutil.copyfile(ROOT / "experiments/meter.swift", main)
            executable = temp / "sweep-fixture"
            subprocess.run(["swiftc", "-O", "-D", "METER_FIXTURES", main,
                            ROOT / "tests/sweep_fixture.swift", "-o", executable], check=True)
            path = temp / "signal.wav"
            acoustic.make_signal(path, acoustic.ONSETS, music=True, stronger_music=True, sweep=True)
            with wave.open(str(path)) as file:
                source = file.readframes(file.getnframes())
            fixture = temp / "fixture"
            for pcm, expected in ((source, 8), (music_probe.make_music(len(source)//6, stronger=True), 0)):
                fixture.write_bytes(pcm)
                subprocess.run([executable, fixture, str(expected)], capture_output=True, check=True, timeout=15)
