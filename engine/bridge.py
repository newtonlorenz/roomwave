"""Native stereo capture and paced HTTP/WAV output to one selected room."""

import argparse
import array
import collections
import contextlib
from dataclasses import dataclass
import fcntl
import json
import math
import os
from pathlib import Path
from typing import Callable, Sequence
import random
import re
import secrets
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

RATE = 48000
FRAMES = 480
# Startup trim in milliseconds, then initial reserve in 480-frame blocks.
MUSIC_BUFFERS = {
    "music": (300, 3),
    "music-low": (345, 4),
    "music-quick": (360, 4),
    "music-safe": (225, 8),
}
CAPTURE_BYTES = FRAMES * 2 * 4
BLOCK = FRAMES * 4
SILENCE = bytes(BLOCK)
SIZE = (0xffffff00 // BLOCK) * BLOCK
HEADER = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + SIZE, b"WAVE",
                     b"fmt ", 16, 1, 2, RATE, RATE * 4, 4, 16, b"data", SIZE)
# A very quiet keepalive prevents a silent stream from being abandoned at startup.
_rng = random.Random(6259)
NOISE = [array.array("h", (_rng.randint(-4, 4) for _ in range(FRAMES * 2))).tobytes()
         for _ in range(64)]
STATE = Path.home() / "Library" / "Application Support" / "Roomwave"
_print_lock = threading.Lock()


def emit(event, **details):
    with _print_lock:
        try:
            print(json.dumps(dict(event=event, **details)), flush=True)
        except BrokenPipeError:
            pass


class ConfigurationError(RuntimeError):
    pass


class SourceChanged(Exception):
    pass


class SpeakerStopped(SourceChanged):
    pass


def _encode_pcm(raw, width):
    samples = array.array("f", raw)
    count = len(samples)
    if raw == bytes(count * samples.itemsize):
        return bytes(count * width)

    scale = 1 << (8 * width - 1)
    high = 1.0 - 1.0 / scale
    # At this exponent, adjacent binary64 values are one PCM code apart.
    # Adding a float32 sample rounds once to nearest-even. The offset has
    # zero low bits, so those bytes now hold the signed PCM code, even below
    # zero. The whole input range lies safely inside the same exponent.
    offset = 1.5 * (2 ** 52) / scale

    def saturated(x):
        if math.isnan(x):
            return offset
        return offset - 1.0 if x < -1.0 else offset + high

    words = [offset + x if -1.0 <= x <= high else saturated(x) for x in samples]
    encoded = struct.pack(f"<{count}d", *words)
    pcm = bytearray(count * width)
    for lane in range(width):
        pcm[lane::width] = encoded[lane::8]
    return bytes(pcm)


def pcm16(raw):
    """Quantise native float32 to signed, packed little-endian PCM16."""
    return _encode_pcm(raw, 2)


def pcm24(raw):
    """Quantise native float32 directly to signed, packed little-endian PCM24."""
    return _encode_pcm(raw, 3)

@dataclass(frozen=True)
class WaveFormat:
    bits: int
    encode: Callable[[bytes], bytes]
    header: bytes
    silence: bytes
    noise: Sequence[bytes]
    blocks: int
    content_length: int

    def capture_block(self, raw):
        block = self.encode(raw)
        if block == self.silence and not any(memoryview(raw).cast("f")):
            # The sender recognises this exact object as idle. Quiet programme
            # that rounds to the same PCM codes must keep its quantised samples.
            return self.silence
        return block


def wave_format(name="wav16"):
    if name == "wav16":
        return WaveFormat(16, pcm16, HEADER, SILENCE, NOISE, SIZE // BLOCK, SIZE + len(HEADER))
    if name != "wav24":
        raise ConfigurationError("Unknown WAV format")
    frame_bytes = 6
    block_bytes = FRAMES * frame_bytes
    blocks = (0xffffffff - 36) // block_bytes
    size = blocks * block_bytes
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size + 36, b"WAVE",
                         b"fmt ", 16, 1, 2, RATE, RATE * frame_bytes, frame_bytes, 24,
                         b"data", size)
    # Equal keepalive amplitude at both depths. Build once per capture session.
    noise = [b"".join((n * 256).to_bytes(3, "little", signed=True) for n in array.array("h", block))
             for block in NOISE]
    return WaveFormat(24, pcm24, header, bytes(block_bytes), noise, blocks, size + len(header))


class Capture:
    input_waiters = 0
    music_reference = None
    taken_at = None

    def observe_music(self, raw, read_at, remaining):
        reference = self.music_reference
        if reference is not None:
            # Backdate the acoustic feature timestamp across a batched pipe read.
            reference.offer(raw, read_at - remaining / (RATE * 2 * 4))

    def stop_observing_music(self):
        reference = self.music_reference
        if reference is not None:
            reference.cancel()

    def __init__(self, args):
        selected = getattr(args, "format", "wav16")
        self.wave = wave_format("wav16" if getattr(args, "recover", False) else selected)
        self.queue = collections.deque(maxlen=24)
        self.lock = threading.Lock()
        self.input_ready = threading.Condition(self.lock)
        self.target = 8
        self.live = False
        self.drops = self.underruns = self.sent = 0
        self.last_capture = 0
        self.error = None
        self.format_seen = threading.Event()
        self.ready = threading.Event()
        cmd = [str(args.tap), "--stereo", "--chunk-duration", "0.005"]
        if args.test_pid:
            cmd.extend(["--include-processes", str(args.test_pid)])
        if not args.monitor_local:
            cmd.append("--mute")
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self.readers = [(threading.Thread(target=self.metadata, daemon=True), self.proc.stderr),
                        (threading.Thread(target=self.pump, daemon=True), self.proc.stdout)]
        for reader, _ in self.readers:
            reader.start()

    def metadata(self):
        for line in self.proc.stderr:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("message_type") == "metadata":
                meta = record.get("data", {})
                if (meta.get("sample_rate"), meta.get("channels_per_frame"),
                        meta.get("encoding")) != (RATE, 2, "pcm_f32le"):
                    self.error = ConfigurationError("Set the Mac output to 48 kHz stereo in Audio MIDI Setup.")
                self.format_seen.set()

    def pump(self):
        if not self.format_seen.wait(7) or self.error:
            return
        remainder = bytearray()
        for data in iter(lambda: self.proc.stdout.read(8192), b""):
            read_at = time.monotonic()
            remainder.extend(data)
            while len(remainder) >= CAPTURE_BYTES:
                raw = remainder[:CAPTURE_BYTES]
                del remainder[:CAPTURE_BYTES]
                self.observe_music(raw, read_at, len(remainder))
                block = self.wave.capture_block(raw)
                with self.lock:
                    if self.live and len(self.queue) == self.queue.maxlen:
                        self.drops += 1
                    self.queue.append((read_at, block))
                    if self.input_waiters:
                        self.input_ready.notify_all()
                    self.last_capture = time.monotonic()
                self.ready.set()

    def wait_for_input(self, timeout):
        with self.input_ready:
            if self.queue:
                return True
            self.input_waiters += 1
            try:
                return self.input_ready.wait_for(lambda: bool(self.queue), timeout)
            finally:
                self.input_waiters -= 1

    def check(self):
        if self.error:
            raise self.error
        if self.proc.poll() is not None:
            raise RuntimeError("Audio capture ended. Check System Audio Recording permission.")
        if self.ready.is_set() and time.monotonic() - self.last_capture > 3:
            raise RuntimeError("Audio capture stalled.")

    def start_live(self, target, *, initial=None):
        with self.lock:
            self.target = target
            keep = target if initial is None else initial
            while len(self.queue) > keep:
                self.queue.popleft()
            self.live = True

    def take(self):
        with self.lock:
            if self.queue:
                self.sent += 1
                self.taken_at, block = self.queue.popleft()
                return block
            self.taken_at = None
            self.underruns += 1
            return self.wave.silence

    def close(self):
        self.stop_observing_music()
        self.format_seen.set()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2)
        for reader, pipe in self.readers:
            reader.join(timeout=2)
            if not reader.is_alive():
                pipe.close()
        emit("capture_stats", sent_blocks=self.sent, underruns=self.underruns, dropped=self.drops)


class ArrivalCapture(Capture):
    """Read 5 ms chunks directly from the native stereo capture helper."""

    frame_bytes = CAPTURE_BYTES // 2

    def __init__(self, args):
        self.closing = threading.Event()
        self.pump_done = threading.Event()
        super().__init__(args)

    def pump(self):
        self.arrival = threading.Condition(self.lock)
        try:
            if not self.format_seen.wait(7) or self.error:
                return
            remainder = bytearray()
            while not self.closing.is_set():
                data = self.proc.stdout.read(8192)
                if not data:
                    return
                read_at = time.monotonic()
                remainder.extend(data)
                while len(remainder) >= self.frame_bytes:
                    raw = remainder[:self.frame_bytes]
                    del remainder[:self.frame_bytes]
                    self.observe_music(raw, read_at, len(remainder))
                    block = self.wave.encode(raw)
                    with self.arrival:
                        # Before live, only the newest input could ever be used.
                        # During live, apply backpressure instead of overwriting.
                        available = self.arrival.wait_for(
                            lambda: self.closing.is_set() or not self.live
                            or len(self.queue) < self.queue.maxlen, timeout=1)
                        if self.closing.is_set():
                            return
                        if not available:
                            self.error = RuntimeError("The live audio writer stalled.")
                            return
                        self.last_capture = time.monotonic()
                        self.queue.append((read_at, block))
                        self.arrival.notify_all()
                    self.ready.set()
        finally:
            self.pump_done.set()
            with self.arrival:
                self.arrival.notify_all()

    def close(self):
        self.closing.set()
        if hasattr(self, "arrival"):
            with self.arrival:
                self.arrival.notify_all()
        super().close()


class Lease:
    """Expire across machine sleep as well as a delayed or failed topology check."""
    def __init__(self):
        self.until = self.wall_until = 0

    def renew(self):
        self.until = time.monotonic() + 1.5
        self.wall_until = time.time() + 1.5

    def valid(self):
        return time.monotonic() < self.until and time.time() < self.wall_until


class MusicClock:
    """Borrow a little speaker headroom after late input, then give it back.

    Only the *send time* changes. Audio always advances by 480 frames. The
    receiver still owns the playback clock. Limit the extra reserve to 40 ms.
    A separate deadline guards against replaying a stale connection.
    """
    LIMIT = .040
    HOLD = 1.5
    MIN_GAP = .006
    MAX_LATE = .080
    MAX_WRITE_GAP = .100

    def __init__(self, shorter_speaker_buffer=False):
        self.shorter_speaker_buffer = shorter_speaker_buffer
        self.extra = 0.0
        self.hold_until = 0.0
        self.last_due = None
        self.latest = None
        self.stalls = 0

    def deadline(self, base, last_write):
        if self.last_due is not None and base >= self.hold_until:
            # Release up to 12.5 ms per second, spread across ordinary writes.
            self.extra = max(0.0, self.extra - .000125)
        due = base + self.extra
        self.last_due = due
        # A late timer and missing capture share the same deadline. A block
        # already in the queue can catch up provided both clocks allow it.
        # Bound time since the last write and total slip independently so
        # repeated stalls cannot keep moving the limit forward.
        if self.shorter_speaker_buffer:
            self.latest = min(last_write + self.MAX_WRITE_GAP, base + self.LIMIT + self.MAX_LATE)
        else:
            self.latest = due + self.MAX_LATE
        return max(due, last_write + self.MIN_GAP)

    def input_timeout(self, now):
        if not self.shorter_speaker_buffer:
            return .060
        return max(0.0, self.latest - now)

    def observe(self, ready, waited):
        late = ready - self.last_due
        if ready > self.latest:
            return False
        # A late timer with a full input queue needs catch-up, not a larger
        # input reserve. Charge only time actually spent waiting for capture.
        if waited >= .003 and late >= .003:
            self.stalls += 1
            self.extra = min(self.LIMIT, self.extra + min(waited, late))
            self.hold_until = ready + self.HOLD
        return True


class LiveResponse:
    """Keep one WAV clock across the player's metadata probe and Range GET.

    The pacing thread is the only writer of live audio. A new handler lends
    it the response socket and waits for retirement. Retain at most 120 ms of
    packed audio in RAM to cover a read racing a completed send. Never seek
    to arbitrary offsets or start a second capture consumer.
    """
    HISTORY = 12
    WAIT = .075

    def __init__(self, stream, own, handler):
        self.stream, self.own = stream, own
        self.wave = stream.wave
        self.offset = len(self.wave.header)
        self.recent = collections.deque(maxlen=self.HISTORY)
        self.condition = threading.Condition()
        self.pending = None
        self.current = (handler, None)
        self.closed = False
        self.started = False
        self.resumes = 0
        self.probes = 0

    def permitted(self):
        return (not self.closed and self.stream.generation == self.own and
                self.stream.lease.valid() and not self.stream.stop.is_set())

    def follow(self, handler):
        # The player sometimes re-reads the header in a separate request
        # immediately before resuming the original stream. Never dequeue audio
        # or replace the live producer for that request.
        value = handler.headers.get("Range")
        if value is None or value == "bytes=0-":
            if self.permitted():
                handler.headers_for_wave(head=False)
                handler.wfile.write(self.wave.header + self.wave.noise[0])
                self.probes += 1
            return
        match = re.fullmatch(r"bytes=([0-9]{1,10})-", value)
        offset = int(match[1]) if match else -1
        done = threading.Event()
        width = len(self.wave.silence)
        with self.condition:
            # Leave room for the next block to be appended before handover.
            oldest = self.offset - min(len(self.recent), self.HISTORY - 1) * width
            ok = (self.permitted() and self.pending is None and
                  oldest <= offset <= self.offset and offset < self.wave.content_length)
            if ok:
                self.pending = (handler, done, offset)
                self.condition.notify_all()
        if not ok:
            handler.send_error(416)
            return
        # The writer signals the previous client on handover and all remaining
        # clients on exit, including shutdown, timeouts and lease revocation.
        while not done.wait(.25):
            if not self.permitted():
                return

    def _swap(self, wait):
        with self.condition:
            if wait and self.pending is None:
                self.condition.wait_for(lambda: self.pending is not None or not self.permitted(), self.WAIT)
            if self.pending is None or not self.permitted():
                return False
            handler, done, offset = self.pending
            self.pending = None
            previous, retired = self.current
            self.current = (handler, done)
            available = self.offset - offset
        if retired is not None:
            retired.set()
        else:
            # The original request thread now services the replacement.
            with contextlib.suppress(OSError):
                previous.connection.shutdown(socket.SHUT_WR)
        if available < 0:
            handler.send_error(416)
            raise ConnectionAbortedError("Player requested unsent audio")
        handler.headers_for_wave(head=False, offset=offset)
        if available:
            tail = b"".join(self.recent)
            if available > len(tail) or not self.permitted():
                raise ConnectionAbortedError("Expired resume window")
            handler.wfile.write(tail[-available:])
        self.resumes += 1
        emit("stream_resumed", generation=self.own, replay_bytes=available)
        return True

    def write(self, block):
        if not self.permitted():
            raise ConnectionAbortedError("Live stream expired")
        with self.condition:
            self.recent.append(block)
            self.offset += len(block)
        # A range arriving during a send can reference that very block. On
        # takeover _swap delivers its unsent suffix once, without a new RIFF.
        if self._swap(False):
            return len(block)
        if not self.permitted():
            raise ConnectionAbortedError("Live stream expired")
        try:
            written = self.current[0].wfile.write(block)
            self.started = True
            return written
        except OSError:
            if self.started and self._swap(True):
                return len(block)
            raise

    def close(self):
        with self.condition:
            self.closed = True
            if self.pending is not None:
                self.pending[1].set()
                self.pending = None
            if self.current[1] is not None:
                self.current[1].set()
            self.recent.clear()
            self.condition.notify_all()


class Stream:
    def __init__(self, cap, target, stop, trim, cushion):
        self.cap, self.target, self.stop = cap, target, stop
        self.trim, self.cushion = trim, cushion
        self.lease = Lease()
        suffix = "/stream.wav" if self.wave.bits == 24 else "/stream.raw"
        self.route = "/" + secrets.token_urlsafe(24) + suffix
        self.lock = threading.Lock()
        self.generation = 0
        self.active = self.live = self.played = False
        self.claimed = False
        self.last_write = 0
        self.short_buffer = False
        self.allow_resume = False
        self.response = None
        self.music = False
        self.shorter_speaker_buffer = False
        self.quick_start = False
        self.music_clock = None
        self.recovering = False
        # Both senders produce at most 200 blocks/s in steady state; leave
        # headroom for bursts and bound memory even without a supervisor.
        self.sender_delays = collections.deque(maxlen=2048)

    def configure_pacing(self, profile, recovering=False):
        self.short_buffer = profile in {"fast", "music-safe"} and not recovering
        self.quick_start = profile == "music-quick" and not recovering
        self.shorter_speaker_buffer = self.quick_start or (profile == "music-low" and not recovering)
        self.music = self.shorter_speaker_buffer or (profile == "music" and not recovering)
        self.recovering = recovering or profile == "music-safe"

    @property
    def paced_warmup_blocks(self):
        return 170 if self.quick_start else 260

    def wrote(self, own, captured_at):
        finished = time.monotonic()
        with self.lock:
            if own != self.generation:
                return
            self.last_write = finished
            if captured_at is not None:
                self.sender_delays.append((finished, finished - captured_at))

    def report_sender_delay(self):
        cutoff = time.monotonic() - 5
        with self.lock:
            if not self.live:
                return
            generation = self.generation
            while self.sender_delays and self.sender_delays[0][0] < cutoff:
                self.sender_delays.popleft()
            count = len(self.sender_delays)
            average = sum(delay for _, delay in self.sender_delays) * 1000 / count if count else None
            health = {}
            if self.music_clock is not None:
                health = dict(extra_ms=round(self.music_clock.extra * 1000),
                              stalls=self.music_clock.stalls)
        emit("sender_delay", generation=generation, samples=count,
             mean_ms=round(average, 2) if average is not None else None, **health)

    @property
    def wave(self):
        # Synthetic capture sources may implement just the block queue interface.
        wave = getattr(self.cap, "wave", None)
        return wave if isinstance(wave, WaveFormat) else wave_format()

    def allowed(self, address, path):
        return (address == self.target.ip and path == self.route and
                self.lease.valid() and not self.stop.is_set())

    def send(self, handler):
        handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        handler.connection.settimeout(.150 if self.allow_resume else 1)
        with self.lock:
            # The renderer can probe during either of the two warm-up stages.
            # Once payload has flowed, it owns one timeline until close.
            follow = self.response if self.response is not None and self.response.started else None
            orphan = (self.allow_resume and follow is None and
                      handler.headers.get("Range") not in (None, "bytes=0-"))
            if follow is None and not orphan:
                self.generation += 1
                own = self.generation
                self.sender_delays.clear()
                if self.live:
                    self.cap.stop_observing_music()
                    emit("stream_disconnected")
                self.active, self.live = True, False
                with self.cap.lock:
                    self.cap.live = False
                self.last_write = time.monotonic()
                response = LiveResponse(self, own, handler) if self.allow_resume else None
                self.response = response
        if orphan:
            handler.send_error(416)
            return
        if follow is not None:
            with contextlib.suppress(OSError):
                follow.follow(handler)
            return
        try:
            handler.headers_for_wave(head=False)
            handler.wfile.write(self.wave.header)
            self.pace(response or handler.wfile, own)
        except OSError:
            pass
        finally:
            if response is not None:
                response.close()
                if response.probes or response.resumes:
                    emit("stream_requests", generation=own, probes=response.probes, resumes=response.resumes)
            with self.lock:
                if own == self.generation:
                    self.response = None
                    self.active = self.live = False
                    self.cap.stop_observing_music()
                    emit("stream_disconnected")
                    with self.cap.lock:
                        self.cap.live = False

    def pace(self, writer, own):
        wave = self.wave
        trim = self.trim
        warm = self.paced_warmup_blocks
        # Quick start keeps the freshest two blocks at handover. Build the
        # other two blocks of the normal reserve over the next 40 writes.
        # Each still carries 480 untouched frames. No live blocks are skipped.
        ramp_blocks = 40
        ramp_ms = 20 if self.quick_start else 0
        first_at = 80 if self.quick_start else 100
        first = (trim - ramp_ms if self.quick_start else min(trim, 200)) // 5
        second = 0 if self.quick_start else (trim - min(trim, 200)) // 5
        start = time.monotonic()
        extra = drift = 0.0
        clock = MusicClock(self.shorter_speaker_buffer) if self.music else None
        for k in range(wave.blocks):
            if first_at <= k < first_at + first or 200 <= k < 200 + second:
                extra += .005
            if ramp_ms and warm < k <= warm + ramp_blocks:
                extra += ramp_ms / (1000 * ramp_blocks)
            if k > warm:
                with self.cap.lock:
                    reserve = round(clock.extra * 100) if clock else 0
                    depth_error = self.cap.target + reserve - len(self.cap.queue)
                drift += max(-.000001, min(.000001, depth_error * .0000002))
            due = start + k * .01 + extra + drift
            if clock and k >= warm:
                due = clock.deadline(due, self.last_write)
            elif self.short_buffer and k > warm:
                # Restore the normal schedule after a late callback without
                # sending a burst of adjacent 10 ms chunks in one scheduler tick.
                due = max(due, self.last_write + .005)
            if self.stop.wait(max(0, due - time.monotonic())):
                return
            late = False
            if (self.short_buffer or clock) and k >= warm:
                waiting = time.monotonic()
                timeout = clock.input_timeout(waiting) if clock else .060
                late = not self.cap.wait_for_input(timeout)
                if clock and not late:
                    now = time.monotonic()
                    late = not clock.observe(now, now - waiting)
            if late:
                with self.lock:
                    if own != self.generation or not self.lease.valid() or self.stop.is_set():
                        return
                    self.cap.error = RuntimeError("Capture exceeded the available reserve. Reconnecting.")
                # Allow the supervisor to check ownership and release a playing
                # source before HTTP EOF makes a renderer report STOPPED. No
                # further audio is written. Stop wakes the handler on cleanup.
                self.stop.wait(2)
                return
            with self.lock:
                if own != self.generation or not self.lease.valid() or self.stop.is_set():
                    return
                if k == warm:
                    self.music_clock = clock
                    if self.quick_start:
                        self.cap.start_live(self.cushion, initial=2)
                    else:
                        self.cap.start_live(self.cushion)
                    self.played = self.live = True
                    emit("live_ready", generation=own, trim_ms=trim, cushion_ms=self.cushion * 10,
                         format=f"wav{wave.bits}", recovering=self.recovering, quick_start=self.quick_start)
                block = self.cap.take() if k >= warm else wave.silence
                captured_at = self.cap.taken_at if isinstance(self.cap, Capture) else None
            filler = block is wave.silence
            writer.write(wave.noise[k % len(wave.noise)] if filler else block)
            self.wrote(own, None if filler else captured_at)


class ArrivalStream(Stream):
    """Drive live output directly from incoming frames, with no added reservoir."""

    def __init__(self, cap, target, stop, trim, cushion):
        super().__init__(cap, target, stop, trim, cushion)
        self.warm_blocks = 170 if self.wave.bits == 24 else 260

    def permitted(self, own):
        return not self.stop.is_set() and own == self.generation and self.lease.valid()

    def pace(self, writer, own):
        with self.lock:
            if self.played and self.permitted(own):
                self.cap.error = RuntimeError("The speaker reopened the Immediate stream. "
                                              "Recovery uses adaptive 16-bit WAV.")
                return
        if not self.warmup(writer, own):
            return
        with self.lock:
            if not self.permitted(own):
                return
            self.cap.start_live(0)
            self.played = self.live = True
            emit("live_ready", generation=own, format=f"wav{self.wave.bits}", trim_ms=self.trim,
                 cushion_ms=0, step_ms=5, retained_chunks=0)
        # Each advertised 10 ms block contains two 5 ms writes.
        for _ in range((self.wave.blocks - self.warm_blocks) * 2):
            if not self.write_next(writer, own):
                return

    def write_next(self, writer, own):
        block = self.next_frame(own)
        if block is None or not self.permitted(own):
            return False
        # The production socket enforces a one-second write timeout. The frame
        # is already quantised to the selected depth, including digital silence.
        captured_at = getattr(self.cap, "taken_at", None)
        writer.write(block)
        self.wrote(own, captured_at)
        with self.cap.lock:
            self.cap.sent += 1
        return True

    def warmup(self, writer, own):
        wave = self.wave
        # WAV24 starts draining after 800 ms in one stage. WAV16 keeps its
        # separately measured two-stage schedule and longer startup.
        first_at = 80 if wave.bits == 24 else 100
        first_trim = self.trim if wave.bits == 24 else min(self.trim, 200)
        first, second = first_trim // 5, (self.trim - first_trim) // 5
        start = time.monotonic()
        extra = 0.0
        for index in range(self.warm_blocks + 1):
            if first_at <= index < first_at + first or 200 <= index < 200 + second:
                extra += .005
            due = start + .010 * index + extra
            if self.stop.wait(max(0, due - time.monotonic())) or not self.permitted(own):
                return False
            if index == self.warm_blocks:
                break
            writer.write(wave.noise[index % len(wave.noise)])
            self.last_write = time.monotonic()
        return True

    def next_frame(self, own):
        cap = self.cap
        deadline = time.monotonic() + 1
        while self.permitted(own):
            with cap.arrival:
                if not cap.queue:
                    if cap.pump_done.is_set() or cap.error:
                        return None
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        cap.error = RuntimeError("No native audio frames for one second.")
                        return None
                    # Arrival notification normally wakes us immediately. The
                    # timeout also honours room cancellation during dead input.
                    cap.arrival.wait(min(.05, remaining))
                    continue
            # Match the production stream→capture lock order and recheck
            # generation before dequeuing on behalf of this HTTP connection.
            with self.lock:
                if not self.permitted(own):
                    return None
                with cap.arrival:
                    if cap.queue:
                        cap.taken_at, frame = cap.queue.popleft()
                        cap.arrival.notify_all()
                        return frame
        return None


def handler_for(stream):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(2)

        def headers_for_wave(self, head, offset=0):
            self.send_response(206 if offset else 200)
            self.send_header("Content-Type", "audio/vnd.wave;codec=1")
            # Keep the original probe response for WAV16. WAV24 declares
            # the full resource length for both GET and HEAD.
            length = 0 if head and stream.wave.bits == 16 else stream.wave.content_length
            self.send_header("Content-Length", str(length - offset))
            if offset:
                self.send_header("Content-Range", f"bytes {offset}-{length - 1}/{length}")
            if not stream.allow_resume:
                self.send_header("Accept-Ranges", "none")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_HEAD(self):
            if stream.allowed(self.client_address[0], self.path):
                self.headers_for_wave(head=True)
            else:
                self.send_error(404)

        def do_GET(self):
            if stream.allowed(self.client_address[0], self.path):
                stream.send(self)
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass
    return Handler


class RoomServer(ThreadingHTTPServer):
    daemon_threads = True

    def verify_request(self, request, address):
        return address[0] == self.room_ip


def metadata(url, protocol="http-get:*:audio/wav:DLNA.ORG_PN=WAV;DLNA.ORG_OP=01;DLNA.ORG_CI=0;"
                           "DLNA.ORG_FLAGS=03700000000000000000000000000000"):
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            '<item id="1" parentID="0" restricted="0"><dc:title>Roomwave Live</dc:title>'
            '<dc:creator>Roomwave</dc:creator><upnp:class>object.item.audioItem.musicTrack</upnp:class>'
            '<res protocolInfo="' + protocol + '">' + escape(url) + '</res></item></DIDL-Lite>')


def owned(target, url):
    return target.av("GetMediaInfo").get("CurrentURI") == url


def transport_snapshot(target):
    return (target.av("GetMediaInfo").get("CurrentURI"),
            target.av("GetTransportInfo").get("CurrentTransportState"))


def can_recover(target, previous):
    uri, state = transport_snapshot(target)
    allowed = (state in {"PLAYING", "TRANSITIONING"} and uri == previous and bool(uri)) or (
        uri == "" and state in {"STOPPED", "NO_MEDIA_PRESENT"})
    # UPnP returns the URI and transport state in separate responses. An
    # apparently idle room can change source while those reads are in flight.
    return allowed and transport_snapshot(target) == (uri, state)


def release_failed_source(target, url, played):
    """Resolve user intent while the HTTP producer still exists."""
    prior = None
    for _ in range(2):
        target.verify()
        uri, state = transport_snapshot(target)
        if uri != url:
            raise SourceChanged()
        if state == "PAUSED_PLAYBACK" or (played and state == "STOPPED"):
            raise SpeakerStopped()
        # A stopped, newly assigned URI is normal when the speaker rejects a
        # format before its first live block. Preserve that startup fallback.
        if state != "PLAYING" and (played or state not in {"STOPPED", "TRANSITIONING"}):
            raise SourceChanged()
        if prior is not None and prior != state:
            raise SourceChanged()
        prior = state
    if not owned(target, url):
        raise SourceChanged()
    # Do not first Stop: doing so destroys the evidence of a user's pause and
    # creates an extra control race. The mutating call revalidates the room.
    target.av("SetAVTransportURI", CurrentURI="", CurrentURIMetaData="")

def remember(path, data):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
        json.dump(data, f)
    os.replace(tmp, path)


def requires_idle_source(args):
    return (args.recover or getattr(args, "auto_connect", False)
            or getattr(args, "profile", None) in {"trial355", "music-safe"})


def supervise(args, target, cap, stream, url, previous, stop):
    profile = getattr(args, "profile", "adaptive")
    if profile == "immediate" and args.recover:
        profile = "adaptive"
    target.verify()
    if stop.is_set():
        return
    # Renderers may probe with HEAD/GET before SetAVTransportURI returns.
    stream.lease.renew()
    # The generic WAV/PCM descriptor also covers packed 24-bit samples.
    didl = metadata(url, "http-get:*:audio/wav:*") if stream.wave.bits == 24 else metadata(url)
    recovery = ("The first retry uses a larger 24-bit buffer." if profile in {"music", "music-low", "music-quick"}
                else "Recovery uses 16-bit WAV.")

    def start_action(action, **fields):
        try:
            target.av(action, **fields)
        except OSError as exc:
            if stream.wave.bits == 24:
                raise RuntimeError(f"The speaker could not start 24-bit WAV. {recovery} {exc}") from exc
            raise

    if requires_idle_source(args) and not can_recover(target, previous):
        raise SourceChanged()
    if stop.is_set():
        return
    start_action("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=didl)
    stream.claimed = True
    remember(STATE / "last-session.json", dict(room=args.room, uri=url))
    target.verify()
    if stop.is_set() or not owned(target, url):
        return
    stream.lease.renew()
    start_action("Play", Speed="1")
    begin = attempt = time.monotonic()
    was_live = False
    retries = errors = 0
    check_transport = begin
    parent = os.getenv("ROOMWAVE_PARENT_PID")
    while not stop.wait(.30):
        if parent and str(os.getppid()) != parent:
            break
        now = time.monotonic()
        if args.seconds and now - begin >= args.seconds:
            break
        cap.check()
        target.verify()
        stream.lease.renew()
        was_live |= stream.live
        if now < check_transport:
            continue
        check_transport = now + 1
        stream.report_sender_delay()
        if not owned(target, url):
            raise SourceChanged()
        state = target.av("GetTransportInfo").get("CurrentTransportState")
        if state == "PAUSED_PLAYBACK" or (was_live and state == "STOPPED"):
            raise SpeakerStopped()
        glitches = cap.drops + cap.underruns
        unstable = profile != "stable" and glitches - errors >= 3
        disconnected = not stream.active and now - max(attempt, stream.last_write) > 5
        stalled = stream.active and now - stream.last_write > 3
        if not (unstable or disconnected or stalled):
            if not stream.live and now - attempt > 16:
                if stream.wave.bits == 24:
                    raise RuntimeError(f"The speaker did not open 24-bit WAV. {recovery}")
                raise RuntimeError("The speaker did not open a playable stream.")
            continue
        # End the session before the bounded supervisor retries at a new
        # reserve or bit depth. A new format needs its own capture and URI.
        if profile == "immediate":
            raise RuntimeError("Immediate playback was interrupted. Recovery uses adaptive 16-bit WAV.")
        if stream.wave.bits == 24:
            raise RuntimeError(f"The 24-bit stream was interrupted. {recovery}")
        if retries >= 2:
            raise RuntimeError("The stream remained unstable after two recovery attempts.")
        retries += 1
        errors = glitches
        with stream.lock:
            stream.generation += 1
            stream.active = stream.live = False
            cap.stop_observing_music()
            stream.short_buffer = False
            stream.recovering = True
            fallback_trim = 350 if profile == "fast" else 200
            stream.trim = min(stream.trim, fallback_trim if retries == 1 else 0)
            stream.cushion = min(16, stream.cushion + 4)
        emit("reconnecting", attempt=retries, trim_ms=stream.trim)
        target.verify()
        if stop.is_set() or not owned(target, url):
            return
        # The URI is already ours. Re-selecting it could overwrite a user's source.
        target.av("Stop")
        if stop.is_set() or not owned(target, url):
            return
        stream.lease.renew()
        target.av("Play", Speed="1")
        was_live = False
        attempt = time.monotonic()


def control_commands(data):
    """Coalesce pending volume changes and the most recent measurement request."""
    delta = 0
    mute = measurement = None
    for line in data.splitlines():
        try:
            command = json.loads(line)
        except (UnicodeError, ValueError):
            continue
        if not isinstance(command, dict):
            continue
        if "measure_music" in command:
            token, generation = command["measure_music"], command.get("generation")
            if type(token) is int and 0 < token <= 0x7fffffff and type(generation) is int:
                measurement = (token, generation)
            continue
        adjustment, muted = command.get("delta"), command.get("mute")
        if type(adjustment) is not int or not -100 <= adjustment <= 100:
            continue
        if muted is not None and type(muted) is not bool:
            continue
        delta += adjustment
        if muted is not None:
            mute = muted
    return max(-100, min(100, delta)), mute, measurement


def monitor_room_mute(target, stream, stop):
    """Use the supervisor's room lease. A slow GetMute must never delay audio."""
    while not stop.is_set():
        generation = stream.generation
        if stream.live and stream.lease.valid():
            muted = target.read_mute()
            if (stream.live and stream.generation == generation and stream.lease.valid()
                    and not stop.is_set()):
                emit("room_mute", generation=generation, muted=muted)
            stop.wait(2)
        else:
            stop.wait(.25)


def handle_volume_input(descriptor, target, stream, url, stop):
    """Read the app's private pipe off the audio and topology-check threads."""
    pending = b""
    while not stop.is_set():
        try:
            readable, _, _ = select.select([descriptor], [], [], .2)
            if not readable:
                continue
            data = os.read(descriptor, 4096)
        except OSError:
            return
        if not data:
            return
        complete, sep, pending = (pending + data).rpartition(b"\n")
        if len(pending) > 1024:
            return
        if not sep or not stream.live or stop.is_set():
            continue
        delta, mute, measurement = control_commands(complete)
        generation = stream.generation

        def still_live():
            return (stream.live and stream.generation == generation
                    and stream.lease.valid() and not stop.is_set())

        if measurement is not None and measurement[1] == generation:
            from music_reference import MusicReference
            with stream.lock:
                if still_live():
                    MusicReference.start(measurement[0], stream.cap, emit)
        if not delta and mute is None:
            continue
        try:
            result = target.adjust_playback_volume(url, still_live, delta, mute)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            emit("system_volume_unavailable")
        else:
            if result:
                emit("system_volume", **result)


def initial_buffer(profile, trim_ms, recovering, audio_format="wav16"):
    if profile in MUSIC_BUFFERS and not recovering:
        if audio_format != "wav24":
            raise ConfigurationError("Adaptive music requires 24-bit WAV.")
        # Extra room at the speaker absorbs a late Mac callback. The first
        # guarded retry restores a larger reserve on both sides at 24 bits.
        return MUSIC_BUFFERS[profile]
    if profile == "trial355" and not recovering:
        if audio_format != "wav24":
            raise ConfigurationError("The 355 ms listening trial requires 24-bit WAV.")
        return 355, 8
    if profile == "stable":
        return 0, 12
    if not recovering and profile in {"fast", "immediate"}:
        # Keep the room's Adaptive startup margin. These modes shorten only
        # the Mac queue, which can be tested independently of speaker buffering.
        return trim_ms, 4 if profile == "fast" else 0
    return trim_ms, 8


def run(args, target, stop):
    target.verify()
    if stop.is_set():
        return
    path = STATE / "last-session.json"
    try:
        record = json.loads(path.read_text())
        previous = record["uri"] if record["room"] == args.room else None
    except (OSError, KeyError, ValueError, TypeError):
        previous = None
    if requires_idle_source(args) and not can_recover(target, previous):
        raise SourceChanged()
    trim, cushion = initial_buffer(args.profile, args.trim_ms, args.recover, getattr(args, "format", "wav16"))
    immediate = args.profile == "immediate" and not args.recover
    capture_type = ArrivalCapture if immediate else Capture
    stream_type = ArrivalStream if immediate else Stream
    with contextlib.ExitStack() as stack:
        cap = capture_type(args)
        stack.callback(cap.close)
        deadline = time.monotonic() + 7
        while not cap.ready.wait(.1):
            if stop.is_set():
                return
            cap.check()
            if time.monotonic() >= deadline:
                raise ConfigurationError("Capture did not initialise. Check System Audio Recording permission.")
        stream = stream_type(cap, target, stop, trim, cushion)
        stream.configure_pacing(args.profile, args.recover)
        stream.allow_resume = not immediate and getattr(args, "format", "wav16") == "wav24" and not args.recover
        server = RoomServer((target.local_ip, 0), handler_for(stream))
        server.room_ip = target.ip
        stack.callback(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        stack.callback(server.shutdown)
        url = f"http://{target.local_ip}:{server.server_port}{stream.route}"
        clear_on_exit = True
        threading.Thread(target=monitor_room_mute, args=(target, stream, stop), daemon=True).start()
        if getattr(args, "system_volume_input", False):
            threading.Thread(target=handle_volume_input, args=(sys.stdin.fileno(), target, stream, url, stop),
                             daemon=True).start()
        try:
            supervise(args, target, cap, stream, url, previous, stop)
        except SourceChanged:
            clear_on_exit = False
            path.unlink(missing_ok=True)
            raise
        except ValueError:
            # Includes a rejected room identity or topology. Never send cleanup
            # commands to a room that failed these checks.
            clear_on_exit = False
            raise
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            if stream.claimed and not stop.is_set():
                clear_on_exit = False
                try:
                    release_failed_source(target, url, stream.played)
                except SourceChanged:
                    path.unlink(missing_ok=True)
                    raise
                except (OSError, subprocess.TimeoutExpired):
                    # An unreachable room keeps its receipt. A bounded retry
                    # must recheck the selected room and current transport.
                    pass
                else:
                    path.unlink(missing_ok=True)
            raise
        finally:
            stop.set()
            stack.close()
            if clear_on_exit:
                try:
                    target.verify()
                    if owned(target, url):
                        target.av("Stop")
                        target.verify()
                        if owned(target, url):
                            target.av("SetAVTransportURI", CurrentURI="", CurrentURIMetaData="")
                            path.unlink(missing_ok=True)
                except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
                    pass


def main():
    import rooms
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["run"])
    parser.add_argument("--room", required=True)
    parser.add_argument("--tap", required=True, type=Path)
    parser.add_argument("--profile", default="adaptive", choices=["adaptive", "stable", "fast", "immediate", "trial355", *MUSIC_BUFFERS])
    parser.add_argument("--format", choices=["wav16", "wav24"], default="wav16",
                        help="Stereo PCM precision; automatic recovery uses compatible WAV16")
    parser.add_argument("--trim-ms", type=int, default=350, choices=range(0, 351, 25))
    parser.add_argument("--test-pid", type=int)
    parser.add_argument("--monitor-local", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--auto-connect", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--system-volume-input", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--seconds", type=int, default=0)
    args = parser.parse_args()
    if args.profile in MUSIC_BUFFERS and (args.recover or args.format != "wav24"):
        parser.error("Adaptive music requires --format wav24 without --recover.")
    if args.profile == "trial355" and (args.recover or args.auto_connect or args.format != "wav24"):
        parser.error("The 355 ms listening trial requires a manual connection and --format wav24.")
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (STATE / "bridge.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ConfigurationError("Another Roomwave session is running.") from None
            if not args.tap.is_file() or not os.access(args.tap, os.X_OK):
                raise ConfigurationError("The audio capture helper is missing.")
            run(args, rooms.resolve(args.room), stop)
    except SpeakerStopped:
        emit("speaker_stopped")
    except SourceChanged:
        emit("external_source_changed")
    except (ConfigurationError, rooms.UnsafeRoom) as exc:
        emit("error", message=str(exc))
        return 3
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        emit("error", message=str(exc))
        return 2
    finally:
        emit("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
