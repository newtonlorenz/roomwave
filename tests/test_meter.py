"""Compile the production detector with its synthetic-only entry point."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "macOS Swift compiler required")
class MeterTests(unittest.TestCase):
    def test_synthetic_pulse_continuity(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            main = temp / "main.swift"
            shutil.copyfile(root / "experiments" / "meter.swift", main)
            binary = temp / "fixtures"
            subprocess.run(["swiftc", "-O", "-D", "METER_FIXTURES", str(main),
                            str(root / "tests" / "meter_fixture.swift"), "-o", str(binary)], check=True)
            test = subprocess.run([binary], check=True, capture_output=True, text=True)
            self.assertIn("90 synthetic pulse trials", test.stdout)
            self.assertIn("90 synthetic envelope trials", test.stdout)
