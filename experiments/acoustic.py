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


def make_signal(path, onsets):
    # Generate true 24-bit input for every candidate, including the WAV16 control.
    data = bytearray(round((onsets[-1] + 4) * RATE) * 6)
    for start in onsets:
        for i in range(4800):
            envelope = min(1, i / 240, (4799 - i) / 240)
            value = round(8500 * 256 * envelope * math.sin(2 * math.pi * 1373 * i / RATE))
            offset = 6 * (round(start * RATE) + i)
            data[offset:offset + 6] = value.to_bytes(3, "little", signed=True) * 2
    with wave.open(str(path), "wb") as file:
        file.setparams((2, 3, RATE, 0, "NONE", ""))
        file.writeframes(data)


def match_pulses(markers, heard, max_delay_ms):
    # Score distinct, ordered matches. Tight tolerance and irregular gaps reduce
    # false matches. Report counts and individual delays even on incomplete runs.
    best = []
    scatter = float("inf")
    for marker in markers:
        for onset in heard:
            offset = onset - marker
            if not 25 <= offset <= max_delay_ms:
                continue
            remain = heard[:]
            hits = []
            for t in markers:
                if remain:
                    i = min(range(len(remain)), key=lambda j: abs(remain[j] - t - offset))
                    if abs(remain[i] - t - offset) <= 35:
                        hits.append(remain[i] - t)
                        remain = remain[i + 1:]
            deviation = sum(abs(v - statistics.median(hits)) for v in hits)
            if (len(hits), -deviation) > (len(best), -scatter):
                best, scatter = hits, deviation
    return [round(v, 1) for v in best]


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
    onsets = tuple(t + (args.quiet_gap if i >= 4 else 0) for i, t in enumerate(ONSETS))
    trial_seconds = (26 if args.format.startswith("flac") else 18) + args.quiet_gap
    source_has_low_bits = False
    markers, heard, events = [], [], []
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
        events.append(dict(event=kind, **fields))
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
        path = Path(folder) / "signal.wav"
        make_signal(path, onsets)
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
        reader = threading.Thread(target=listen, daemon=True)
        reader.start()
        player = subprocess.Popen(["/usr/bin/afplay", str(path)])
        stack.callback(close_child, player)
        stop = threading.Event()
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
        if native24:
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
        base = bridge.Stream
        class MeasuredStream(base):
            def __init__(self, cap, target, stop, trim, cushion):
                super().__init__(cap, target, stop, trim, args.cushion_ms // 10)
        stack.enter_context(patch.object(bridge, "Stream", MeasuredStream))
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
                                      monitor_local=False, profile="adaptive", trim_ms=args.trim_ms,
                                      format="wav24" if native24 else "wav16",
                                      seconds=trial_seconds, recover=False)
            bridge.run(options, target, stop)
        close_child(meter)
        reader.join(timeout=2)
    delays = match_pulses(markers, heard, 9000)
    ready = [e for e in events if e["event"] == "live_ready"]
    stats = next((e for e in events if e["event"] == "capture_stats"), {})
    complete = (len(delays) == len(markers) == len(ONSETS) and len(ready) == 1
                and ready[0]["trim_ms"] == args.trim_ms and stats.get("sent_blocks", 0) > 0
                and stats.get("underruns") == stats.get("dropped") == 0
                and not any(e["event"] == "reconnecting" for e in events))
    return dict(format=args.format, native_wav24=native24, pacing=args.pacing, quiet=args.quiet, live_zero=args.live_zero, quiet_gap_s=args.quiet_gap,
                captured_sub_16bit_detail=source_has_low_bits, trim_ms=args.trim_ms, cushion_ms=args.cushion_ms,
                expected=len(ONSETS), captured=len(markers), heard=len(heard),
                delays_ms=delays, median_ms=round(statistics.median(delays), 1) if len(delays) >= 5 else None,
                complete=complete, events=events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--room", required=True, help="Explicitly selected, idle Sonos room ID")
    parser.add_argument("--tap", required=True, type=Path)
    parser.add_argument("--meter", required=True, type=Path)
    parser.add_argument("--trim-ms", type=int, default=350, choices=range(0, 501, 25))
    parser.add_argument("--cushion-ms", type=int, default=80, choices=range(20, 121, 10))
    parser.add_argument("--format", default="wav16", choices=("wav16", "wav24", "l24", "flac24", "flac-pad", "flac-preroll", "flac-both", "flac-fixed"))
    parser.add_argument("--pacing", choices=("standard", "ramp", "pull"), default="standard")
    silence = parser.add_mutually_exclusive_group()
    silence.add_argument("--quiet", action="store_true", help="Sparse low-level WAV16 keepalive")
    silence.add_argument("--live-zero", action="store_true", help="Keep startup filler, send zero for live silence")
    parser.add_argument("--quiet-gap", type=int, default=0, choices=range(0, 25),
                        help="Additional silent seconds between the fourth and fifth pulse")
    options = parser.parse_args()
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
