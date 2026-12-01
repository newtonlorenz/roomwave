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


def make_signal(path):
    data = array.array("h", [0]) * (RATE * 20 * 2)
    for start in ONSETS:
        for i in range(4800):
            envelope = min(1, i / 240, (4799 - i) / 240)
            value = round(8500 * envelope * math.sin(2 * math.pi * 1373 * i / RATE))
            offset = 2 * (round(start * RATE) + i)
            data[offset] = data[offset + 1] = value
    with wave.open(str(path), "wb") as file:
        file.setparams((2, 2, RATE, 0, "NONE", ""))
        file.writeframes(data.tobytes())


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
    trial_seconds = 26 if args.format == "flac24" else 18
    markers, heard, events = [], [], []
    def observe(raw):
        now = time.monotonic_ns() / 1e6
        if markers and now - markers[-1] < 250:
            return
        left = array.array("f", raw)[::2]
        if max(left) > .003:
            # Only the generated player is tapped. Its signal contains silence
            # and one tone. The timestamp is at capture-block arrival.
            markers.append(now)
    def event(kind, **fields):
        events.append(dict(event=kind, **fields))
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
        path = Path(folder) / "signal.wav"
        make_signal(path)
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
        if args.format == "flac24":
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
        # Isolate all state from the regular application. Refuse to replace any
        # new source selected during microphone and capture startup.
        with patch.object(bridge, "can_recover", lambda *unused: (require_idle() is None)):
            options = SimpleNamespace(room=args.room, tap=args.tap, test_pid=player.pid,
                                      monitor_local=False, profile="adaptive", trim_ms=args.trim_ms,
                                      seconds=trial_seconds, recover=True)
            bridge.run(options, target, stop)
        close_child(meter)
        reader.join(timeout=2)
    delays = match_pulses(markers, heard, 9000 if args.format == "flac24" else 1500)
    ready = [e for e in events if e["event"] == "live_ready"]
    stats = next((e for e in events if e["event"] == "capture_stats"), {})
    complete = (len(delays) == len(markers) == len(ONSETS) and len(ready) == 1
                and ready[0]["trim_ms"] == args.trim_ms and stats.get("sent_blocks", 0) > 0
                and stats.get("underruns") == stats.get("dropped") == 0
                and not any(e["event"] == "reconnecting" for e in events))
    return dict(format=args.format, trim_ms=args.trim_ms, cushion_ms=args.cushion_ms,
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
    parser.add_argument("--format", default="wav16", choices=("wav16", "flac24"))
    options = parser.parse_args()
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
