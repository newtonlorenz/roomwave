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
import secrets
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


def pcm16(raw):
    """Quantise native float32 to signed PCM, preserving the full 16-bit grid."""
    samples = array.array("f", raw)
    # Both macOS architectures are little endian. Power-of-two scaling is exact.
    return array.array("h", (0 if math.isnan(x) else
                             round(max(-1.0, min(32767 / 32768, x)) * 32768)
                             for x in samples)).tobytes()


def pcm24(raw):
    """Quantise native float32 directly to packed, signed little-endian PCM24."""
    samples = array.array("f", raw)
    values = (0 if math.isnan(x) else round(max(-1.0, min(8388607 / 8388608, x)) * 8388608)
              for x in samples)
    return b"".join(v.to_bytes(3, "little", signed=True) for v in values)


@dataclass(frozen=True)
class WaveFormat:
    bits: int
    encode: Callable[[bytes], bytes]
    header: bytes
    silence: bytes
    noise: Sequence[bytes]
    blocks: int
    content_length: int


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
    def __init__(self, args):
        selected = getattr(args, "format", "wav16")
        self.wave = wave_format("wav16" if getattr(args, "recover", False) else selected)
        self.queue = collections.deque(maxlen=24)
        self.lock = threading.Lock()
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
        threading.Thread(target=self.metadata, daemon=True).start()
        threading.Thread(target=self.pump, daemon=True).start()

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
            remainder.extend(data)
            while len(remainder) >= CAPTURE_BYTES:
                block = self.wave.encode(remainder[:CAPTURE_BYTES])
                del remainder[:CAPTURE_BYTES]
                with self.lock:
                    if self.live and len(self.queue) == self.queue.maxlen:
                        self.drops += 1
                    self.queue.append(block)
                    self.last_capture = time.monotonic()
                self.ready.set()

    def check(self):
        if self.error:
            raise self.error
        if self.proc.poll() is not None:
            raise RuntimeError("Audio capture ended. Check System Audio Recording permission.")
        if self.ready.is_set() and time.monotonic() - self.last_capture > 3:
            raise RuntimeError("Audio capture stalled.")

    def start_live(self, target):
        with self.lock:
            self.target = target
            while len(self.queue) > target:
                self.queue.popleft()
            self.live = True

    def take(self):
        with self.lock:
            if self.queue:
                self.sent += 1
                return self.queue.popleft()
            self.underruns += 1
            return self.wave.silence

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=2)
        emit("capture_stats", sent_blocks=self.sent, underruns=self.underruns, dropped=self.drops)


class Lease:
    """Expire across machine sleep as well as a delayed or failed topology check."""
    def __init__(self):
        self.until = self.wall_until = 0

    def renew(self):
        self.until = time.monotonic() + 1.5
        self.wall_until = time.time() + 1.5

    def valid(self):
        return time.monotonic() < self.until and time.time() < self.wall_until


class Stream:
    def __init__(self, cap, target, stop, trim, cushion):
        self.cap, self.target, self.stop = cap, target, stop
        self.trim, self.cushion = trim, cushion
        self.lease = Lease()
        suffix = "/stream.wav" if self.wave.bits == 24 else "/stream.raw"
        self.route = "/" + secrets.token_urlsafe(24) + suffix
        self.lock = threading.Lock()
        self.generation = 0
        self.active = self.live = False
        self.last_write = 0

    @property
    def wave(self):
        # Synthetic capture sources may implement just the block queue interface.
        wave = getattr(self.cap, "wave", None)
        return wave if isinstance(wave, WaveFormat) else wave_format()

    def allowed(self, address, path):
        return (address == self.target.ip and path == self.route and
                self.lease.valid() and not self.stop.is_set())

    def send(self, handler):
        with self.lock:
            self.generation += 1
            own = self.generation
            self.active, self.live = True, False
            with self.cap.lock:
                self.cap.live = False
            self.last_write = time.monotonic()
        try:
            handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            handler.connection.settimeout(1)
            handler.headers_for_wave(head=False)
            handler.wfile.write(self.wave.header)
            self.pace(handler.wfile, own)
        except OSError:
            pass
        finally:
            with self.lock:
                if own == self.generation:
                    self.active = self.live = False
                    emit("stream_disconnected")
                    with self.cap.lock:
                        self.cap.live = False

    def pace(self, writer, own):
        wave = self.wave
        trim = self.trim
        first = min(trim, 200) // 5
        second = (trim - min(trim, 200)) // 5
        start = time.monotonic()
        extra = drift = 0.0
        for k in range(wave.blocks):
            if 100 <= k < 100 + first or 200 <= k < 200 + second:
                extra += .005
            if k > 260:
                with self.cap.lock:
                    depth_error = self.cap.target - len(self.cap.queue)
                drift += max(-.000001, min(.000001, depth_error * .0000002))
            if self.stop.wait(max(0, start + k * .01 + extra + drift - time.monotonic())):
                return
            with self.lock:
                if own != self.generation or not self.lease.valid() or self.stop.is_set():
                    return
                if k == 260:
                    self.cap.start_live(self.cushion)
                    self.live = True
                    emit("live_ready", trim_ms=trim, cushion_ms=self.cushion * 10,
                         format=f"wav{wave.bits}")
                block = self.cap.take() if k >= 260 else wave.silence
            writer.write(wave.noise[k % len(wave.noise)] if block == wave.silence else block)
            self.last_write = time.monotonic()


def handler_for(stream):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(2)

        def headers_for_wave(self, head):
            self.send_response(200)
            self.send_header("Content-Type", "audio/vnd.wave;codec=1")
            # Keep the original probe response for WAV16. WAV24 declares
            # the full resource length for both GET and HEAD.
            length = 0 if head and stream.wave.bits == 16 else stream.wave.content_length
            self.send_header("Content-Length", str(length))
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


def can_recover(target, previous):
    uri = target.av("GetMediaInfo").get("CurrentURI")
    state = target.av("GetTransportInfo").get("CurrentTransportState")
    return (state in {"PLAYING", "TRANSITIONING"} and uri == previous and bool(uri)) or (
        uri == "" and state in {"STOPPED", "NO_MEDIA_PRESENT"})


def remember(path, data):
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
        json.dump(data, f)
    os.replace(tmp, path)


def supervise(args, target, cap, stream, url, previous, stop):
    target.verify()
    if args.recover and not can_recover(target, previous):
        raise SourceChanged()
    target.verify()
    if stop.is_set():
        return
    # Renderers may probe with HEAD/GET before SetAVTransportURI returns.
    stream.lease.renew()
    # The generic WAV/PCM descriptor also covers packed 24-bit samples.
    didl = metadata(url, "http-get:*:audio/wav:*") if stream.wave.bits == 24 else metadata(url)
    def start_action(action, **fields):
        try:
            target.av(action, **fields)
        except OSError as exc:
            if stream.wave.bits == 24:
                raise RuntimeError("The speaker could not start 24-bit WAV. "
                                   "Recovery uses 16-bit WAV. " + str(exc)) from exc
            raise

    start_action("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=didl)
    remember(STATE / "last-session.json", dict(room=args.room, uri=url))
    target.verify()
    if stop.is_set() or not owned(target, url):
        return
    stream.lease.renew()
    start_action("Play", Speed="1")
    begin = attempt = time.monotonic()
    was_live = False
    retries = errors = last_glitches = 0
    clean_since = None
    hinted_generation = None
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
        if not owned(target, url):
            raise SourceChanged()
        state = target.av("GetTransportInfo").get("CurrentTransportState")
        if state == "PAUSED_PLAYBACK" or (was_live and state == "STOPPED"):
            raise SpeakerStopped()
        glitches = cap.drops + cap.underruns
        if not stream.live or glitches != last_glitches or stream.generation != hinted_generation:
            clean_since = None
            hinted_generation = stream.generation
        elif clean_since is None:
            clean_since = now
        elif (args.profile == "adaptive" and stream.trim < 350
              and now - clean_since >= 120):
            # Apply on the next connection. Changing trim mid-track causes gaps.
            emit("adaptive_trim", trim_ms=stream.trim + 25)
            clean_since = float("inf")
        last_glitches = glitches
        unstable = args.profile != "stable" and glitches - errors >= 3
        disconnected = not stream.active and now - max(attempt, stream.last_write) > 5
        stalled = stream.active and now - stream.last_write > 3
        if not (unstable or disconnected or stalled):
            if not stream.live and now - attempt > 16:
                if stream.wave.bits == 24:
                    raise RuntimeError("The speaker did not open 24-bit WAV. Recovery uses 16-bit WAV.")
                raise RuntimeError("The speaker did not open a playable stream.")
            continue
        # A new bit depth requires a new URI and capture format. End this session
        # and let the bounded supervisor start a fresh WAV16 capture after cleanup.
        if stream.wave.bits == 24:
            raise RuntimeError("The 24-bit stream was interrupted. Recovery uses 16-bit WAV.")
        if retries >= 2:
            raise RuntimeError("The stream remained unstable after two recovery attempts.")
        retries += 1
        errors = glitches
        with stream.lock:
            stream.generation += 1
            stream.active = stream.live = False
            fallback_trim = 350 if args.profile == "fast" else 200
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


def initial_buffer(profile, trim_ms, recovering, audio_format="wav16"):
    if profile == "stable":
        return 0, 12
    if profile == "fast" and not recovering:
        return (350 if audio_format == "wav24" else 400), 4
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
    if args.recover and not can_recover(target, previous):
        raise SourceChanged()
    trim, cushion = initial_buffer(args.profile, args.trim_ms, args.recover, getattr(args, "format", "wav16"))
    with contextlib.ExitStack() as stack:
        cap = Capture(args)
        stack.callback(cap.close)
        deadline = time.monotonic() + 7
        while not cap.ready.wait(.1):
            if stop.is_set():
                return
            cap.check()
            if time.monotonic() >= deadline:
                raise ConfigurationError("Capture did not initialise. Check System Audio Recording permission.")
        stream = Stream(cap, target, stop, trim, cushion)
        server = RoomServer((target.local_ip, 0), handler_for(stream))
        server.room_ip = target.ip
        stack.callback(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        stack.callback(server.shutdown)
        url = f"http://{target.local_ip}:{server.server_port}{stream.route}"
        leave_controls = False
        try:
            supervise(args, target, cap, stream, url, previous, stop)
        except SourceChanged:
            leave_controls = True
            raise
        finally:
            stop.set()
            # Release capture before any possibly slow network cleanup.
            stack.close()
            if leave_controls:
                path.unlink(missing_ok=True)
            else:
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
    parser.add_argument("--profile", default="adaptive", choices=["adaptive", "stable", "fast"])
    parser.add_argument("--format", choices=["wav16", "wav24"], default="wav16",
                        help="Stereo PCM precision; automatic recovery uses compatible WAV16")
    parser.add_argument("--trim-ms", type=int, default=350, choices=range(0, 351, 25))
    parser.add_argument("--test-pid", type=int)
    parser.add_argument("--monitor-local", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--seconds", type=int, default=0)
    args = parser.parse_args()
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
