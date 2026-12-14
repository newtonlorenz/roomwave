"""Run a six-second, silent-output HDMI check with a local synthetic source."""
import argparse
import math
from pathlib import Path
import re
import select
import subprocess
import tempfile
import time
import wave


def fixture(path):
    # Three seconds of silence while the process tap starts. The tiny test
    # signal stays below -109 dBFS even if local playback resumes unexpectedly.
    with wave.open(str(path), "wb") as file:
        file.setparams((2, 3, 48000, 0, "NONE", "not compressed"))
        file.writeframes(bytes(48000 * 6 * 3))
        period = b"".join(round(28 * math.sin(2 * math.pi * hz * i / 48000)).to_bytes(3, "little", signed=True)
                          for i in range(480) for hz in (1000, 1600))
        file.writeframes(period * 200)
        file.writeframes(bytes(48000 * 6 * 8))


def check(hdmi):
    router = Path(__file__).resolve().parents[1] / "build/cinema/roomwave-cinema"
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "probe.wav"
        fixture(path)
        with subprocess.Popen(["/usr/bin/afplay", path]) as player:
            test = None
            try:
                time.sleep(.45)
                test = subprocess.Popen([router, "--check", hdmi, str(player.pid), "6"],
                                        stdout=subprocess.PIPE, text=True)
                if not select.select([test.stdout], [], [], 1.6)[0]:
                    raise SystemExit("Capture took too long to start. Check the audio recording permission.")
                header = test.stdout.readline()
                if not header.startswith("CHECK (output silent)"):
                    raise SystemExit("Silent check did not start.")
                print(header.strip(), flush=True)
                output, _ = test.communicate(timeout=9)
                print(output.strip())
                count = re.search(r"(\d+) non-silent input frames", output)
                if test.returncode or not count or not 88000 <= int(count[1]) <= 104000:
                    raise SystemExit("Could not verify the two-second source signal.")
            finally:
                player.terminate()
                if test is not None:
                    if test.poll() is None:
                        test.terminate()
                    try:
                        test.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        test.kill()
                        test.wait()
                    test.stdout.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hdmi", help="Exact name from roomwave-cinema --list")
    check(parser.parse_args().hdmi)
