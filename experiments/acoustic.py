"""Measure capture-to-microphone delay using only a synthetic test player."""
import argparse
import array
import contextlib
import fcntl
import json
import math
from pathlib import Path
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge
import rooms

# Uneven spacing distinguishes this sequence from an unrelated periodic noise.
ONSETS = (9, 9.53, 10.74, 11.48, 12.96, 13.87, 14.51, 15.69)
RATE = 48000


def make_signal(path, onsets, startup_probe=False):
    # Generate true 24-bit input for every candidate, including the WAV16 control.
    data = bytearray(round((onsets[-1] + 4) * RATE) * 6)
    tones = [(t, 4800) for t in onsets]
    if startup_probe:
        tones += [(2 + i * .32, 3840) for i in range(15)]
    for start, frames in tones:
        for i in range(frames):
            envelope = min(1, i / 240, (frames - 1 - i) / 240)
            value = round(8500 * 256 * envelope * math.sin(2 * math.pi * 1373 * i / RATE))
            offset = 6 * (round(start * RATE) + i)
            data[offset:offset + 6] = value.to_bytes(3, "little", signed=True) * 2
    with wave.open(str(path), "wb") as file:
        file.setparams((2, 3, RATE, 0, "NONE", ""))
        file.writeframes(data)


def matched_indices(markers, heard, max_delay_ms):
    # Score distinct, ordered matches. Tight tolerance and irregular gaps reduce
    # false matches. Report counts and individual delays even on incomplete runs.
    best = []
    scatter = float("inf")
    for marker in markers:
        for onset in heard:
            offset = onset - marker
            if not 25 <= offset <= max_delay_ms:
                continue
            cursor = 0
            hits = []
            for index, t in enumerate(markers):
                if cursor < len(heard):
                    i = min(range(cursor, len(heard)), key=lambda j: abs(heard[j] - t - offset))
                    if abs(heard[i] - t - offset) <= 35:
                        hits.append((index, i))
                        cursor = i + 1
            values = [heard[j] - markers[i] for i, j in hits]
            centre = statistics.median(values) if values else 0
            deviation = sum(abs(v - centre) for v in values)
            if (len(hits), -deviation) > (len(best), -scatter):
                best, scatter = hits, deviation
    return best


def wire_tone(block, name):
    """Detect positive excursions of the synthetic left channel on the wire."""
    if name == "float32":
        return max(memoryview(block).cast("f")[::2], default=0) > .003
    width = {"wav16": 2, "aiff16": 2, "wav24": 3, "aiff24": 3, "wav32": 4}[name]
    big = name.startswith("aiff")
    offset = 0 if big else width - 2
    view = memoryview(block)
    return any(int.from_bytes(view[i:i + 2], "big" if big else "little", signed=True) > 98
               for i in range(offset, len(block), 2 * width))


def stages(capture, wire, acoustic, expected=len(ONSETS)):
    if not len(capture) == len(wire) == len(acoustic) == expected:
        return {}
    local = [round(w - c, 2) for c, w in zip(capture, wire)]
    speaker = [round(total - first, 2) for total, first in zip(acoustic, local)]
    if min(local) < 0 or min(speaker) < 0:
        return {}
    return {"capture_to_write_ms": local, "write_to_microphone_ms": speaker}


def startup_landmark(writes, heard, connect_ms, downstream):
    """Match the first live prelude write using that run's steady acoustic delay."""
    if not writes or not downstream:
        return None
    predicted = writes[0] + statistics.median(downstream)
    hits = [h for h in heard if h >= writes[0] and abs(h - predicted) <= 55]
    if len(hits) == 1:
        return round(hits[0] - connect_ms, 1)
    return None

def close_child(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def measure(args):
    target = rooms.resolve(args.room)
    def require_idle():
        target.verify()
        if (target.av("GetMediaInfo").get("CurrentURI") or
                target.av("GetTransportInfo").get("CurrentTransportState") not in {"STOPPED", "NO_MEDIA_PRESENT"}):
            raise RuntimeError("The selected room has a source. Stop it and clear it before measuring.")
    require_idle()
    onsets = tuple(t + 9 * repeat + (args.quiet_gap if repeat or i >= 4 else 0)
                   for repeat in range(args.pulse_sets) for i, t in enumerate(ONSETS))
    trial_seconds = (26 if args.format.startswith("flac") else 18) + args.quiet_gap + 9 * (args.pulse_sets - 1)
    source_has_low_bits = False
    markers, heard, events, wire, pulses = [], [], [], [], []
    start = write_start = None
    def observe(raw):
        nonlocal source_has_low_bits
        now = time.monotonic_ns() / 1e6
        if markers and now - markers[-1] < 250:
            return
        left = array.array("f", raw)[::2]
        if max(left) > .003:
            # Only the generated player is tapped. Its signal contains silence
            # and one tone. The timestamp is at capture-block arrival.
            markers.append(now)
            source_has_low_bits |= any(round(x * 8388608) % 256 for x in left)
    def event(kind, **fields):
        if kind == "live_ready" and start is not None and write_start is not None:
            now = time.monotonic()
            fields.update(connect_to_live_ms=round((now - start) * 1000, 1),
                          stream_to_live_ms=round((now - write_start) * 1000, 1))
        events.append(dict(event=kind, **fields))
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
        path = Path(folder) / "signal.wav"
        make_signal(path, onsets, args.startup_probe)
        meter = subprocess.Popen([args.meter, str(trial_seconds + 8)], stdout=subprocess.PIPE, text=True)
        stack.callback(close_child, meter)
        line = meter.stdout.readline()
        if not line or json.loads(line).get("event") != "microphone_ready":
            raise RuntimeError("The tone detector needs microphone access.")
        def listen():
            for line in meter.stdout:
                record = json.loads(line)
                if record.get("event") == "acoustic_tone":
                    heard.append(record["monotonic_ns"] / 1e6)
                elif record.get("event") == "acoustic_pulse":
                    pulses.append(record)
        reader = threading.Thread(target=listen, daemon=True)
        reader.start()
        player_start = time.monotonic()
        player = subprocess.Popen(["/usr/bin/afplay", str(path)])
        stack.callback(close_child, player)
        stop = threading.Event()
        if args.microframes:
            import warmup
            stack.enter_context(warmup.install(bridge, args.warmup))
        if args.riff_padding:
            import riff_padding
            stack.enter_context(riff_padding.install(bridge, args.riff_padding))
        if args.microframes:
            import microframes
            stack.enter_context(microframes.install(bridge, 5, reserve_ms=args.frame_reserve_ms))
        if args.live_zero:
            import quiet
            stack.enter_context(quiet.live_zero(bridge))
        if args.quiet:
            import quiet
            stack.enter_context(quiet.install(bridge))
        if args.pacing != "standard":
            import pacing
            stack.enter_context(pacing.install(bridge, args.pacing))
        native24 = args.format == "wav24" and hasattr(bridge, "wave_format")
        if args.format in {"aiff16", "aiff24", "wav32", "float32"}:
            if args.format.startswith("aiff"):
                import aiff_wire as adapter
            else:
                import wide_wave as adapter
            stack.enter_context(adapter.install(bridge, args.format, on_capture=observe))
        elif native24:
            encode = bridge.pcm24
            def measured24(raw):
                observe(raw)
                return encode(raw)
            stack.enter_context(patch.object(bridge, "pcm24", measured24))
        elif args.format in {"wav24", "l24"}:
            import pcm_wire
            stack.enter_context(pcm_wire.install(bridge, args.format, on_capture=observe))
        elif args.format in {"flac-pad", "flac-preroll", "flac-both", "flac-fixed"}:
            import flac_reservoir
            blocks = {"flac-pad": 0, "flac-preroll": 260, "flac-both": 260, "flac-fixed": 4000}[args.format]
            stack.enter_context(flac_reservoir.install(
                bridge, on_capture=observe, padding_bytes=65536 if args.format in {"flac-pad", "flac-both"} else 0,
                verbatim_blocks=blocks))
        elif args.format == "flac24":
            import flac_live
            stack.enter_context(flac_live.install(bridge, on_capture=observe))
        else:
            original = bridge.pcm16
            def measured(raw):
                observe(raw)
                return original(raw)
            stack.enter_context(patch.object(bridge, "pcm16", measured))
        stream_name = "ArrivalStream" if args.product_profile == "immediate" else "Stream"
        base = getattr(bridge, stream_name)
        class MeasuredStream(base):
            def __init__(self, cap, target, stop, trim, cushion):
                super().__init__(cap, target, stop, trim, cushion if args.product_profile else args.cushion_ms // 10)
            def pace(self, writer, own):
                nonlocal write_start
                write_start = time.monotonic()
                if not args.wire_timing:
                    return super().pace(writer, own)
                class TimedWriter:
                    def write(sink, block):
                        result = writer.write(block)
                        now = time.monotonic_ns() / 1e6
                        if (self.live and (not wire or now - wire[-1] >= 250)
                                and wire_tone(block, args.format)):
                            wire.append(now)
                        return result
                return super().pace(TimedWriter(), own)
        stack.enter_context(patch.object(bridge, stream_name, MeasuredStream))
        stack.enter_context(patch.object(bridge, "STATE", Path(folder)))
        stack.enter_context(patch.object(bridge, "emit", event))
        # Check for source changes immediately before selecting the trial URL.
        # A manual connection exercises the real format choice. Automatic
        # recovery intentionally reverts to 16-bit and is tested separately.
        original_av = type(target).av
        def guarded_av(instance, action, **values):
            if action == "SetAVTransportURI" and values.get("CurrentURI"):
                require_idle()
            return original_av(instance, action, **values)
        with patch.object(type(target), "av", guarded_av):
            options = SimpleNamespace(room=args.room, tap=args.tap, test_pid=player.pid,
                                      monitor_local=False, profile=args.product_profile or "adaptive", trim_ms=args.trim_ms,
                                      format="wav24" if native24 else "wav16",
                                      seconds=trial_seconds, recover=False)
            start = time.monotonic()
            bridge.run(options, target, stop)
        close_child(meter)
        reader.join(timeout=2)
    early_write, early_heard = [], []
    if args.startup_probe:
        # A two-second silent interval separates the two generated programmes.
        boundary = (player_start + 7.7) * 1000
        early_write = [t for t in wire if t < boundary]
        early_heard = [t for t in heard if t < boundary]
        markers, wire, heard = ([t for t in times if t >= boundary] for times in (markers, wire, heard))
    pairs = matched_indices(markers, heard, 9000)
    delays = [round(heard[j] - markers[i], 1) for i, j in pairs]
    stage_times = stages(markers, wire, delays, len(onsets))
    # Keep relative event times so a reader can investigate timing outliers and
    # spurious detections without a microphone recording or host timestamps.
    timeline = ({name: [round(value - markers[0], 2) for value in values]
                 for name, values in (("capture_ms", markers), ("write_ms", wire), ("microphone_ms", heard))}
                if markers else {})
    ready = [e for e in events if e["event"] == "live_ready"]
    # Keep each matched detection's identity, including on incomplete runs.
    assessed = {p["monotonic_ns"] / 1e6: p for p in pulses}
    details = []
    for i, j in pairs:
        pulse = assessed.get(heard[j], {"assessment": "unverified"})
        details.append(dict(capture_index=i, **{key: pulse[key] for key in
                            ("assessment", "covered_core_windows", "weak_core_windows",
                             "longest_weak_run_ms", "observed_tone_ms") if key in pulse}))
    checks = [pulse["assessment"] for pulse in details]
    stats = next((e for e in events if e["event"] == "capture_stats"), {})
    complete = (len(delays) == len(markers) == len(onsets) and len(ready) == 1
                and (args.product_profile or ready[0]["trim_ms"] == args.trim_ms) and stats.get("sent_blocks", 0) > 0
                and stats.get("underruns") == stats.get("dropped") == 0
                and not any(e["event"] == "reconnecting" for e in events))
    return dict(format=args.format, product_profile=args.product_profile,
                warmup="product" if args.product_profile else args.warmup,
                riff_padding_bytes=args.riff_padding,
                startup_probe=args.startup_probe,
                first_pip_after_connect_ms=startup_landmark(early_write, early_heard, start * 1000,
                                                            stage_times.get("write_to_microphone_ms", [])),
                pulse_quality=dict(continuous=checks.count("continuous"), interrupted=checks.count("interrupted"),
                                   unverified=len(onsets)-checks.count("continuous")-checks.count("interrupted")),
                pulse_details=details,
                microframes=args.microframes or bool(ready and ready[0].get("step_ms") == 5), wire_markers=len(wire),
                stages=stage_times, timeline=timeline, native_wav24=native24, pacing=args.pacing,
                quiet=args.quiet, live_zero=args.live_zero, quiet_gap_s=args.quiet_gap,
                captured_sub_16bit_detail=source_has_low_bits,
                trim_ms=ready[0]["trim_ms"] if ready else args.trim_ms,
                cushion_ms=ready[0]["cushion_ms"] if ready else (args.frame_reserve_ms if args.microframes else args.cushion_ms),
                expected=len(onsets), captured=len(markers), heard=len(heard),
                delays_ms=delays, median_ms=round(statistics.median(delays), 1) if len(delays) >= 5 else None,
                complete=complete, events=events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--room", required=True, help="Explicitly selected, idle Sonos room ID")
    parser.add_argument("--tap", required=True, type=Path)
    parser.add_argument("--meter", required=True, type=Path)
    parser.add_argument("--trim-ms", type=int, default=350, choices=range(0, 501, 5))
    parser.add_argument("--cushion-ms", type=int, default=80, choices=range(20, 121, 10))
    parser.add_argument("--format", default="wav16", choices=("wav16", "wav24", "aiff16", "aiff24", "wav32", "float32", "l24", "flac24", "flac-pad", "flac-preroll", "flac-both", "flac-fixed"))
    parser.add_argument("--pacing", choices=("standard", "ramp", "pull"), default="standard")
    silence = parser.add_mutually_exclusive_group()
    silence.add_argument("--quiet", action="store_true", help="Sparse low-level WAV16 keepalive")
    silence.add_argument("--live-zero", action="store_true", help="Keep startup filler, send zero for live silence")
    parser.add_argument("--quiet-gap", type=int, default=0, choices=range(0, 25),
                        help="Additional silent seconds between the fourth and fifth pulse")
    parser.add_argument("--microframes", action="store_true", help="Send 5 ms native capture chunks immediately")
    parser.add_argument("--warmup", choices=("standard", "short", "paired", "tail"), default="standard")
    parser.add_argument("--riff-padding", choices=(0, 16384, 65536), type=int, default=0,
                        help="Size of an experimental JUNK chunk before WAV24 data")
    parser.add_argument("--product-profile", choices=("adaptive", "stable", "fast", "immediate"),
                        help="Use the actual app profile, including its initial trim and cushion")
    parser.add_argument("--pulse-sets", choices=(1, 2, 3, 4), type=int, default=1,
                        help="Repeat the eight-pulse programme every nine seconds")
    parser.add_argument("--frame-reserve-ms", type=int, default=0, choices=(0, 10, 20),
                        help="Pace 5 ms writes with this much live capture in reserve")
    parser.add_argument("--wire-timing", action="store_true", help="Timestamp synthetic pulse writes on the HTTP connection")
    parser.add_argument("--startup-probe", action="store_true",
                        help="Play short lead-in pips to measure time from connection request to first audible pip")
    options = parser.parse_args()
    if options.startup_probe and not options.wire_timing:
        parser.error("--startup-probe requires --wire-timing")
    if options.warmup != "standard" and (not options.microframes or options.frame_reserve_ms):
        parser.error("--warmup requires the zero-reserve 5 ms sender")
    if options.riff_padding and (options.format != "wav24" or not options.microframes):
        parser.error("--riff-padding requires --format wav24 --microframes")
    if options.product_profile and (options.format not in {"wav16", "wav24"} or options.microframes
                                    or options.quiet or options.live_zero or options.pacing != "standard"):
        parser.error("--product-profile requires the original app transport")
    if 18 + options.quiet_gap + 9 * (options.pulse_sets - 1) + (8 if options.format.startswith("flac") else 0) > 52:
        parser.error("Pulse sequence exceeds the detector's 60-second observation limit")
    if options.frame_reserve_ms and not options.microframes:
        parser.error("--frame-reserve-ms requires --microframes")
    if options.microframes and (options.format not in {"wav16", "wav24"} or options.pacing != "standard" or options.live_zero or options.quiet):
        parser.error("--microframes requires unmodified WAV16 or WAV24")
    if options.wire_timing and (options.format not in {"wav16", "wav24", "wav32", "float32", "aiff16", "aiff24"}):
        parser.error("--wire-timing requires an uncompressed PCM candidate")
    if options.live_zero and (options.format not in {"wav16", "wav24"} or options.pacing != "standard"):
        parser.error("--live-zero requires standard WAV pacing")
    if options.pacing != "standard" and options.format != "wav16":
        parser.error("Alternate pacing modes are tested only with WAV16")
    if options.quiet and options.format != "wav16":
        parser.error("--quiet is a WAV16 experiment")
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    bridge.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (bridge.STATE / "bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(2, "Disconnect the running Roomwave session before testing.\n")
        print(json.dumps(measure(options)), flush=True)
