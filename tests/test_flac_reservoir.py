import array
import io
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "experiments"))
import flac_live
import flac_reservoir as reservoir


def decode24(data):
    # A large FLAC fixture and decoded PCM can fill both sides of a pipe on macOS.
    with tempfile.TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        return subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-f", "flac", "-i", "pipe:0",
                               "-f", "s24le", "pipe:1"], stdin=source, capture_output=True,
                              check=True, timeout=30).stdout


def metadata_blocks(data):
    assert data.startswith(b"fLaC")
    pos = 4
    blocks = []
    while True:
        tag = data[pos]
        size = int.from_bytes(data[pos + 1:pos + 4], "big")
        pos += 4
        blocks.append((tag & 127, data[pos:pos + size]))
        pos += size
        if tag & 128:
            return blocks


class ReservoirTests(unittest.TestCase):
    def test_padding_checks_lease_between_chunks(self):
        dst = io.BytesIO()
        out = reservoir.Reservoir(dst, lambda: len(dst.getvalue()) < 50, 65536, 0)
        metadata = b"fLaC" + bytes([128, 0, 0, 34]) + bytes(34)
        for value in metadata[:-1]:
            out.write(bytes([value]))
        with self.assertRaises(OSError):
            out.write(metadata[-1:])
        self.assertLess(len(dst.getvalue()), len(reservoir.PAD_CHUNK) + 60)

    def test_padding_after_last_streaminfo(self):
        dst = io.BytesIO()
        out = reservoir.Reservoir(dst, lambda: True, 53, 0)
        out.write(b"fLaC" + bytes([128, 0, 0, 34]) + bytes(34))
        self.assertEqual(metadata_blocks(dst.getvalue()), [(0, bytes(34)), (1, bytes(53))])
        self.assertTrue(out.audio)

    def test_settings_bounds(self):
        for size, count in ((-1, 0), (1048577, 0), (0, 4001), (0, -1)):
            with self.assertRaises(ValueError):
                reservoir.wrap_encoder(None, size, count)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "independent FLAC decoder and frame parser needed")
    def test_every_sample_and_frame(self):
        try:
            library = flac_live.EncoderLibrary()
        except (OSError, subprocess.SubprocessError):
            self.skipTest("libFLAC unavailable")
        rng = random.Random(127)
        # Exercise 1- and 2-byte frame numbers, stereo independence, the 24-bit
        # endpoints, digital silence and transition to normal compressed frames.
        inputs = []
        expected = bytearray()
        for i in range(264):
            if i == 30:
                samples = [0] * 960
            elif i < 260:
                samples = [rng.randint(-4, 4) * 256 for _ in range(960)]
            else:
                samples = [rng.randint(-8388608, 8388607) for _ in range(960)]
                samples[:2] = [-8388608, 8388607]
            inputs.append(array.array("i", samples).tobytes())
            expected.extend(b"".join(x.to_bytes(3, "little", signed=True) for x in samples))

        baseline_frames = None
        for pad, count in ((0, 0), (65536, 0), (0, 260), (65536, 260)):
            with self.subTest(padding=pad, verbatim=count):
                encoded = io.BytesIO()
                fn = reservoir.wrap_encoder(flac_live.encoder, pad, count)
                with fn(library, encoded, lambda: True, 480) as sink:
                    for block in inputs:
                        sink.write(block)
                data = encoded.getvalue()
                parsed = metadata_blocks(data)
                self.assertEqual([x for tag, x in parsed if tag == 1], [bytes(pad)] if pad else [])
                self.assertEqual(parsed[0][0], 0)
                decoded = decode24(data)
                self.assertEqual(decoded, expected)
                dump = subprocess.run(["ffprobe", "-v", "error", "-f", "flac", "-show_packets",
                    "-show_entries", "packet=pos,size,duration", "-of", "json", "pipe:0"],
                    input=data, capture_output=True, check=True)
                packets = json.loads(dump.stdout)["packets"]
                self.assertEqual(len(packets), len(inputs))
                self.assertTrue(all(int(p["duration"]) == 480 for p in packets))
                frames = [data[int(p["pos"]):int(p["pos"]) + int(p["size"])] for p in packets]
                if baseline_frames is None:
                    baseline_frames = frames
                self.assertEqual(frames[count:], baseline_frames[count:])
                if count:
                    self.assertTrue(all(2880 < len(frame) < 2900 for frame in frames[:count]))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "independent FLAC decoder and frame parser needed")
    def test_full_trial_across_three_byte_frame_number(self):
        try:
            library = flac_live.EncoderLibrary()
        except (OSError, subprocess.SubprocessError):
            self.skipTest("libFLAC unavailable")
        # Distinguish neighbouring frames even at near-silence. Exact 24-bit
        # low bits would all disappear in a 16-bit intermediate.
        raw = []
        pcm = []
        for phase in range(7):
            samples = [((i + phase) % 31) - 15 for i in range(960)]
            raw.append(array.array("i", samples).tobytes())
            pcm.append(b"".join(x.to_bytes(3, "little", signed=True) for x in samples))

        limit = 4000
        dst = io.BytesIO()
        encode = reservoir.wrap_encoder(flac_live.encoder, 0, limit)
        with encode(library, dst, lambda: True, 480) as sink:
            for i in range(limit + 1):
                sink.write(raw[i % len(raw)])
        data = dst.getvalue()
        decoded = decode24(data)
        self.assertEqual(decoded, b"".join(pcm[i % len(pcm)] for i in range(limit + 1)))
        report = subprocess.run(["ffprobe", "-v", "error", "-f", "flac", "-show_packets",
            "-show_entries", "packet=pos,size,duration", "-of", "json", "pipe:0"],
            input=data, capture_output=True, check=True)
        packets = json.loads(report.stdout)["packets"]
        self.assertEqual(len(packets), limit + 1)
        self.assertTrue(all(int(p["duration"]) == 480 for p in packets))
        for i, marker in ((2047, bytes.fromhex("dfbf")), (2048, bytes.fromhex("e0a080"))):
            pos = int(packets[i]["pos"]) + 4
            self.assertEqual(data[pos:pos + len(marker)], marker)
        self.assertTrue(all(2880 < int(p["size"]) < 2900 for p in packets[:limit]))
        self.assertLess(int(packets[limit]["size"]), 2880)


if __name__ == "__main__":
    unittest.main()
