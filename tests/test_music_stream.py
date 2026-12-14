"""Adaptive Music pacing and a single protected live WAV timeline."""
from collections import deque
from dataclasses import replace
from http.client import HTTPConnection
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge


class ClockTests(unittest.TestCase):
    def test_wait_for_capture_expands_then_releases_reserve(self):
        clock = bridge.MusicClock()
        self.assertAlmostEqual(clock.deadline(1, .99), 1)
        self.assertTrue(clock.observe(1.025, .02))
        self.assertAlmostEqual(clock.extra, .020)
        self.assertAlmostEqual(clock.deadline(1.01, 1.025), 1.031)
        self.assertTrue(clock.observe(1.064, .032))
        self.assertAlmostEqual(clock.extra, clock.LIMIT)
        self.assertAlmostEqual(clock.deadline(2, 1.8), 2.04)
        for i in range(330):
            base = 3 + i * .01
            due = clock.deadline(base, base - .01)
            self.assertTrue(clock.observe(due, 0))
        self.assertEqual(clock.extra, 0)

    def test_scheduler_stall_is_not_capture_starvation(self):
        clock = bridge.MusicClock()
        clock.deadline(2, 1.99)
        self.assertTrue(clock.observe(2.045, .00001))
        self.assertEqual(clock.extra, 0)
        self.assertAlmostEqual(clock.deadline(2.01, 2.045), 2.051)
        self.assertFalse(clock.observe(2.100, .003))

    def test_shorter_buffer_shares_one_cutoff_for_timer_and_capture(self):
        clock = bridge.MusicClock(shorter_speaker_buffer=True)
        self.assertAlmostEqual(clock.deadline(1, .99), 1)
        self.assertAlmostEqual(clock.input_timeout(1), .090)
        self.assertAlmostEqual(clock.input_timeout(1.015), .075)
        self.assertTrue(clock.observe(1.071, .056))
        self.assertEqual(clock.extra, clock.LIMIT)
        # A late write limits catch-up. Waiting after it must still be
        # bounded relative to the original 10 ms block schedule.
        due = clock.deadline(1.010, 1.071)
        self.assertAlmostEqual(due, 1.077)
        self.assertAlmostEqual(clock.input_timeout(due), .053)
        self.assertEqual(clock.input_timeout(1.135), 0)
        self.assertFalse(clock.observe(1.131, .054))
        normal = bridge.MusicClock()
        normal.deadline(1, .99)
        self.assertAlmostEqual(normal.input_timeout(1.015), .060)

    def test_shorter_buffer_bounds_single_gaps_and_cumulative_slip(self):
        clock = bridge.MusicClock(shorter_speaker_buffer=True)
        clock.deadline(1, .99)
        self.assertFalse(clock.observe(1.091, .091))
        # Reproduce a timer wake 80 ms late with a full 40 ms reserve.
        # 90 ms have elapsed since the previous write. The late timer must
        # not require new audio or earn more reserve.
        clock.extra = .04
        clock.hold_until = 3
        clock.deadline(2, 2.03)
        self.assertTrue(clock.observe(2.11996, 0))
        self.assertEqual(clock.stalls, 0)
        due = clock.deadline(2.01, 2.11996)
        self.assertAlmostEqual(due, 2.12596)
        self.assertAlmostEqual(clock.input_timeout(due), .00404)
        self.assertFalse(clock.observe(2.131, .005))

    def test_shorter_buffer_does_not_follow_recovery(self):
        cap = SimpleNamespace(wave=bridge.wave_format("wav24"))
        stream = bridge.Stream(cap, None, threading.Event(), 345, 4)
        stream.configure_pacing("music-low")
        self.assertTrue(stream.music and stream.shorter_speaker_buffer)
        self.assertFalse(stream.short_buffer or stream.recovering)
        stream.configure_pacing("music-safe")
        self.assertTrue(stream.short_buffer and stream.recovering)
        self.assertFalse(stream.shorter_speaker_buffer or stream.music)
        stream.configure_pacing("music-low", recovering=True)
        self.assertTrue(stream.recovering)
        self.assertFalse(stream.music or stream.shorter_speaker_buffer or stream.short_buffer)

    def test_selection_recovery_and_guard(self):
        for profile, expected in [('music', (300, 3)), ('music-low', (345, 4)),
                                  ('music-quick', (360, 4)), ('music-safe', (225, 8))]:
            self.assertEqual(bridge.initial_buffer(profile, 0, False, 'wav24'), expected)
            with self.assertRaises(bridge.ConfigurationError):
                bridge.initial_buffer(profile, 0, False, 'wav16')
        args = SimpleNamespace(profile="music-safe", recover=False)
        self.assertTrue(bridge.requires_idle_source(args))
        target = Mock()
        target.av.side_effect = lambda *a, **k: dict(CurrentURI='unrelated', CurrentTransportState='PLAYING')
        stream = bridge.Stream(Mock(), target, threading.Event(), 225, 8)
        with self.assertRaises(bridge.SourceChanged):
            bridge.supervise(args, target, Mock(), stream, 'new', 'old', threading.Event())
        self.assertEqual([x.args[0] for x in target.av.call_args_list], ["GetMediaInfo", "GetTransportInfo"])

    def test_stalled_clock_respects_generation(self):
        for revoked in (False, True):
            with self.subTest(revoked=revoked), patch.object(bridge, 'emit'):
                cap = Mock(lock=threading.Lock(), wave=bridge.wave_format('wav24'), error=None)
                stop = Mock()
                stop.wait.return_value = stop.is_set.return_value = False
                stream = bridge.Stream(cap, None, stop, 300, 3)
                stream.music = True
                stream.lease.renew()
                def stall(seconds):
                    if revoked:
                        stream.generation += 1
                    return False
                cap.wait_for_input.side_effect = stall
                sink = Mock()
                stream.pace(sink, 0)
                self.assertEqual(sink.write.call_count, 260)
                cap.take.assert_not_called()
                self.assertEqual(isinstance(cap.error, RuntimeError), not revoked)


class QuickStartTests(unittest.TestCase):
    def test_partial_prefill_grows_without_losing_or_repeating_a_live_block(self):
        # Feed one new numbered block on each 10 ms capture boundary.
        now = 0.0
        sequence = 0
        cap = object.__new__(bridge.Capture)
        cap.lock = threading.Lock()
        cap.input_ready = threading.Condition(cap.lock)
        cap.queue = deque(maxlen=24)
        cap.wave = replace(bridge.wave_format("wav24"), blocks=240)
        cap.sent = cap.underruns = 0
        cap.live = False
        def wait(seconds):
            nonlocal now, sequence
            now += seconds
            while (sequence + 1) * .010 <= now + 1e-8:
                sequence += 1
                cap.queue.append((sequence * .010, sequence.to_bytes(4, "little")))
            return False
        stop = SimpleNamespace(wait=wait, is_set=lambda: False)
        stream = bridge.Stream(cap, None, stop, 360, 4)
        stream.configure_pacing("music-quick")
        stream.lease.valid = lambda: True
        times, blocks, depths = [], [], []
        def write(block):
            times.append(now)
            blocks.append(block)
            depths.append(len(cap.queue))
        with patch.object(bridge.time, "monotonic", lambda: now), patch.object(bridge, "emit") as emit:
            stream.pace(SimpleNamespace(write=write), 0)
        self.assertEqual(len(blocks), cap.wave.blocks)
        self.assertEqual(blocks[:170], [cap.wave.noise[k % len(cap.wave.noise)] for k in range(170)])
        self.assertAlmostEqual(times[170], 2.040, places=6)
        self.assertAlmostEqual(times[210], 2.460, places=4)
        self.assertAlmostEqual(times[-1], 2.750, places=4)
        self.assertEqual(depths[170], 1)
        self.assertIn(depths[210], (3, 4))
        self.assertEqual([int.from_bytes(b, "little") for b in blocks[170:]], list(range(203, 273)))
        self.assertEqual((cap.target, cap.sent, cap.underruns), (4, 70, 0))
        self.assertTrue(emit.call_args.kwargs["quick_start"])

    def test_protected_and_standard_paths_have_their_original_warmup(self):
        cap = SimpleNamespace(wave=bridge.wave_format("wav24"))
        stream = bridge.Stream(cap, None, threading.Event(), 360, 4)
        for profile in ("music", "music-low", "music-safe", "adaptive", "fast", "stable"):
            stream.configure_pacing("music-quick")
            self.assertEqual(stream.paced_warmup_blocks, 170)
            self.assertTrue(stream.music and stream.shorter_speaker_buffer)
            stream.configure_pacing(profile)
            self.assertFalse(stream.quick_start)
            self.assertEqual(stream.paced_warmup_blocks, 260)
        stream.configure_pacing("music-quick", recovering=True)
        self.assertFalse(stream.quick_start or stream.music)
        self.assertEqual(stream.paced_warmup_blocks, 260)


class ReloadTests(unittest.TestCase):
    def setUp(self):
        cap = SimpleNamespace(wave=bridge.wave_format("wav24"), lock=threading.Lock(),
                              live=False, stop_observing_music=Mock())
        self.wave = cap.wave
        self.width = len(self.wave.silence)
        width = self.width
        class Playback(bridge.Stream):
            def pace(self, writer, own):
                for index in range(1, 200):
                    if index == 6:
                        with self.lock:
                            self.live = True
                    if self.stop.wait(.01) or not self.lease.valid() or own != self.generation:
                        break
                    writer.write(bytes([index]) * width)

        local = "127.0.0.1"
        stream = Playback(cap, SimpleNamespace(ip=local), threading.Event(), 300, 3)
        stream.allow_resume = True
        stream.lease.renew()
        self.stream = stream
        self.server = bridge.RoomServer((local, 0), bridge.handler_for(stream))
        self.server.room_ip = local
        self.server.daemon_threads = False
        self.worker = threading.Thread(target=self.server.serve_forever, args=(.01,), daemon=True)
        self.worker.start()
        self.clients = []

    def tearDown(self):
        self.stream.stop.set()
        for client, response in self.clients:
            response.close()
            client.close()
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(1)
        self.assertFalse(self.worker.is_alive())

    def request(self, value=None, route=None):
        client = HTTPConnection(*self.server.server_address, timeout=1)
        client.request('GET', route or self.stream.route, headers={'Range': value} if value else {})
        result = client.getresponse()
        self.clients.append((client, result))
        return result

    def begin(self):
        first = self.request()
        self.assertEqual(first.status, 200)
        self.assertEqual(first.read(44), self.wave.header)
        self.assertEqual(first.read(self.width), bytes([1])*self.width)
        return first

    def test_header_probe_does_not_replace_playback(self):
        first = self.begin()
        self.assertEqual(len(first.read(5*self.width)), 5*self.width)
        self.assertTrue(self.stream.live)
        probe = self.request()
        self.assertEqual(probe.read(44), self.wave.header)
        self.assertEqual(probe.read(self.width), self.wave.noise[0])
        self.assertEqual(first.read(self.width), bytes([7])*self.width)
        self.assertEqual(self.stream.generation, 1)
        self.stream.cap.stop_observing_music.assert_not_called()

    def test_probe_and_resume_during_warmup(self):
        self.begin()
        self.assertFalse(self.stream.live)
        probe = self.request()
        self.assertEqual(probe.read(44), self.wave.header)
        client = self.request(f'bytes={44 + self.width}-')
        self.assertEqual(client.status, 206)
        self.assertEqual(client.read(6 * self.width), b''.join(bytes([i])*self.width for i in range(2, 8)))
        self.assertTrue(self.stream.live)
        self.assertEqual(self.stream.generation, 1)
        self.stream.cap.stop_observing_music.assert_not_called()

    def test_resume_from_exact_byte_then_partial_block(self):
        self.begin()
        length = self.wave.content_length
        for offset in (44 + self.width, 44 + 2*self.width + 47):
            client = self.request(f'bytes={offset}-')
            self.assertEqual(client.status, 206)
            self.assertEqual(client.getheader("Content-Range"), f"bytes {offset}-{length-1}/{length}")
            self.assertEqual(int(client.getheader('Content-Length')), length-offset)
            block, skip = divmod(offset - 44, self.width)
            self.assertEqual(client.read(self.width), bytes([block+1])*(self.width-skip) + bytes([block+2])*skip)
            if skip == 0:
                self.assertEqual(client.read(47), bytes([block+2])*47)
        self.assertEqual(self.stream.generation, 1)
        # Receipt can race the writer bookkeeping immediately after sendall.
        deadline = time.monotonic() + .5
        while self.stream.response.resumes < 2 and time.monotonic() < deadline:
            time.sleep(.002)
        self.assertEqual(self.stream.response.resumes, 2)

    def test_reject_out_of_window_and_revoked_requests(self):
        self.assertEqual(self.request('bytes=2878-').status, 416)
        self.assertEqual(self.stream.generation, 0)
        first = self.begin()
        first.read(14 * self.width)
        for value in ('bytes=44-', 'bytes=1000000000-', 'bytes=-5', 'bytes=0-4,9-20'):
            self.assertEqual(self.request(value).status, 416)
        self.assertEqual(self.request(route='/anything').status, 404)
        self.assertEqual(self.stream.generation, 1)
        self.stream.lease.until = 0
        self.assertEqual(self.request().status, 404)
