"""Synthetic, offline checks of the menu's music-to-microphone comparison."""

import array
import json
import math
import os
import queue
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from engine import bridge, music_reference
from engine.music_reference import MusicReference, energies


ROOT = Path(__file__).resolve().parents[1]
RATE = 48000


def programme(seed, periodic=False):
    rng = random.Random(seed)
    audio = array.array('f')
    repeat = None
    for _ in range(110):
        count = 11520 if periodic else rng.randrange(1600, 6700)
        pitch = rng.choice([165, 220, 247, 293, 349, 392, 440])
        bright = rng.uniform(.03, 1)
        decay = rng.uniform(2, 8)
        if repeat is None or not periodic:
            repeat = array.array('f', (
                .17 * math.exp(-decay * i / count) * min(1, i / 90) * (
                    math.sin(2 * math.pi * pitch * i / RATE) + bright * math.sin(2 * math.pi * 1933 * i / RATE))
                for i in range(count)))
        audio.extend(repeat)
        if len(audio) >= RATE * 9:
            break
    return audio


class ReferenceTests(unittest.TestCase):
    def test_feature_clock_and_stereo(self):
        stereo = array.array('f', [0.25, 0.25]) * 480
        points = energies(stereo.tobytes(), 100)
        self.assertEqual([x[0] for x in points], [99992.5, 99997.5])
        self.assertAlmostEqual(points[0][1], -12.0, places=1)
        self.assertEqual(points[0][2], -100)
        self.assertEqual(energies((array.array('f', [float('nan')]) * 480).tobytes(), 1), [])

    def test_private_control_pipe_returns_only_energy_and_timestamps(self):
        cap = types.SimpleNamespace(music_reference=None)
        lease = types.SimpleNamespace(valid=lambda: True)
        stream = types.SimpleNamespace(cap=cap, live=True, generation=4, lease=lease, lock=threading.Lock())
        received = queue.Queue()
        stop = threading.Event()
        reader, writer = os.pipe()
        audio = array.array('f', [.15, .12] * 480).tobytes()
        with mock.patch.dict(sys.modules, {'music_reference': music_reference}), mock.patch.object(
                bridge, 'emit', side_effect=lambda event, **fields: received.put((event, fields))):
            thread = threading.Thread(target=bridge.handle_volume_input, args=(reader, None, stream, '', stop))
            thread.start()
            try:
                os.write(writer, b'{"measure_music":123,"generation":4}\n')
                deadline = time.monotonic() + 1
                while cap.music_reference is None and time.monotonic() < deadline:
                    time.sleep(.005)
                observer = cap.music_reference
                self.assertIsNotNone(observer)
                for i in range(20):
                    observer.offer(audio, 100 + i * .01)
                event, payload = received.get(timeout=1)
                self.assertEqual(event, 'music_reference')
                self.assertEqual(set(payload), {'id', 'points'})
                self.assertEqual(payload['id'], 123)
                self.assertEqual(len(payload['points']), 40)
                self.assertEqual(payload['points'][0], energies(audio, 100)[0])
            finally:
                if cap.music_reference is not None:
                    cap.music_reference.cancel()
                stop.set()
                os.close(writer)
                thread.join(1)
                os.close(reader)

    def test_one_worker_and_cancel(self):
        cap = types.SimpleNamespace(music_reference=None)
        emit = mock.Mock()
        with mock.patch.object(threading.Thread, 'start') as start:
            MusicReference.start(True, cap, emit)
            self.assertIsNone(cap.music_reference)
            MusicReference.start(8, cap, emit)
            active = cap.music_reference
            MusicReference.start(9, cap, emit)
            start.assert_called_once()
            for i in range(30):
                active.offer(b'x', i)
            self.assertEqual(active.frames.qsize(), 24)
            active.cancel()
            active.run(8, cap, emit)
            self.assertIsNone(cap.music_reference)
            emit.assert_not_called()


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('swiftc'), 'macOS Swift compiler required')
class MusicDelayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.temp.name)
        cls.binary = cls.folder / 'fixture'
        subprocess.run(['swiftc', '-O', str(ROOT / 'App/PlaybackMeasurement.swift'),
                        str(ROOT / 'tests/music_delay_fixture.swift'), '-o', str(cls.binary)], check=True)
        cls.music = programme(30)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def compare(self, reference, mic_source, delay, rate=48000, stop=8.0, shifted=False, right=None):
        rng = random.Random(168)
        points = []
        for i in range(0, min(len(reference), int(stop * RATE)) - 479, 480):
            mono = reference[i:i + 480]
            stereo = array.array('f', [0.0]) * 960
            stereo[0::2] = mono
            stereo[1::2] = mono if right is None else right[i:i + 480]
            # The full reference block becomes available after capture. Model a
            # varying two-millisecond delivery delay relative to the mic clock.
            end = 1 + (i + 480) / RATE + rng.uniform(.0005, .0025)
            points.extend(energies(stereo.tobytes(), end))
        (self.folder / 'reference.json').write_text(json.dumps(points))
        mic = array.array('f')
        filtered = 0.0
        for i in range(round(8.5 * rate)):
            lag = delay + (0.12 if shifted and i > 3.8 * rate else 0)
            k = int((i / rate - lag) * RATE)
            direct = mic_source[k] if 0 <= k < len(mic_source) else 0.0
            echo = mic_source[k-548] if 548 <= k < len(mic_source) else 0.0
            filtered = .45 * filtered + .55 * direct
            mic.append(.37 * filtered + .05 * echo + rng.uniform(-.0008, .0008))
        (self.folder / 'microphone.f32').write_bytes(mic.tobytes())
        result = subprocess.check_output([self.binary, self.folder, str(rate)], text=True).strip()
        return None if result == 'inconclusive' else list(map(int, result.split()))

    def test_speaker_and_microphone_variants(self):
        for delay, rate in [(.118, 48000), (.143, 44100), (.612, 48000), (1.182, 48000)]:
            with self.subTest(delay=delay, rate=rate):
                estimate, windows = self.compare(self.music, self.music, delay, rate)
                self.assertLessEqual(abs(estimate - delay * 1000), 10)
                self.assertGreaterEqual(windows, 3)

    def test_stereo_channels_reach_microphone_at_different_levels(self):
        right = programme(972)
        duration = min(len(self.music), len(right))
        mic = array.array('f', (.65 * a + .35 * b for a, b in zip(self.music, right)))
        estimate, windows = self.compare(self.music[:duration], mic, .276, right=right)
        self.assertLessEqual(abs(estimate - 276), 10)
        self.assertGreaterEqual(windows, 3)

    def test_unrelated_and_repeating_music_and_weak_coverage(self):
        loop = programme(44, periodic=True)
        silent = array.array('f', [0.0]) * len(self.music)
        cases = [(self.music, programme(999), 8), (loop, loop, 8), (silent, silent, 8),
                 (self.music, self.music, 2)]
        for index, (ref, mic, stop) in enumerate(cases):
            with self.subTest(index=index):
                self.assertIsNone(self.compare(ref, mic, .23, stop=stop))
        self.assertIsNone(self.compare(self.music, self.music, .18, shifted=True))
        self.assertIsNone(self.compare(self.music, self.music, 1.68))
