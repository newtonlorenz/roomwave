"""Measure the production capture-to-WAV path on loopback with synthetic 48 kHz PCM.

Run: python3 experiments/latency.py --repeats 3 --seconds 4
Use --json for machine-readable pooled results and individual trial statistics.

Each 10 ms block carries its synthetic sample-completion time and sequence number.
The local renderer reads the same HTTP WAV stream that a speaker would fetch.
No audio device, speaker, network discovery, microphone or acoustic measurement is used.
Jitter25 holds every 100th capture delivery by 25 ms. Stall70 and the optional
stall100 hold it by 70 and 100 ms respectively.
Delayed blocks are delivered in order when capture resumes. Manual cushions use
350 ms trim. The music profiles use their production trim and buffer settings.
Startup, including the profile's keepalive blocks, and the 10 ms
acquisition span of each timestamped block are excluded from the steady-state lag.
Percentiles pool all marked blocks across repeats (nearest rank). Missing counts
gaps between received sequence numbers. Placeholders count live ticks filled with
keepalive instead of captured PCM. Neither count includes expected startup trim.
"""

import argparse
import array
from collections import defaultdict
import contextlib
import http.client
import json
import math
from pathlib import Path
import random
import shlex
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge

SCENARIOS = {"clean": 0, "jitter25": 25, "stall70": 70, "stall100": 100}
# Low-amplitude exact-grid markers survive both original and full-range PCM quantisers.
MAGIC = 4096
TAG = struct.Struct("<h12h")
FLOAT_TAG = struct.Struct("<13f")
TICK_NS = 10_000_000


def synthetic_capture(scenario, programme_path=None):
    print(json.dumps({"message_type": "metadata", "data": {"sample_rate": 48000,
          "channels_per_frame": 2, "encoding": "pcm_f32le"}}), file=sys.stderr, flush=True)
    padding = bytes(bridge.BLOCK * 2 - FLOAT_TAG.size)
    programme = Path(programme_path).read_bytes() if programme_path else None
    start = time.monotonic_ns()
    sequence = 0
    while True:
        stamp = start + sequence * TICK_NS
        # The input clock keeps running while the software delivering blocks stalls.
        delay_ms = SCENARIOS[scenario] if sequence >= 350 and sequence % 100 == 50 else 0
        wait = (stamp + delay_ms * 1_000_000 - time.monotonic_ns()) / 1e9
        if wait > 0:
            time.sleep(wait)
        if programme:
            offset = sequence * bridge.CAPTURE_BYTES % len(programme)
            data = programme[offset:offset + bridge.CAPTURE_BYTES]
        else:
            payload = struct.pack("<IQ", sequence, stamp)
            marker = FLOAT_TAG.pack(MAGIC / 32768, *(value / 32768 for value in payload))
            data = marker + padding
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        sequence += 1


def music_programme():
    from music_probe import make_music, SCORE, STEP_MS
    from programme_bed import RATE, SILENT_FRAMES
    frames = len(SCORE) * STEP_MS * RATE // 1000
    packed = bytes(make_music(SILENT_FRAMES + frames)[SILENT_FRAMES * 6:])
    samples = array.array("f", (int.from_bytes(packed[i:i+3], "little", signed=True) / (1 << 23)
                                for i in range(0, len(packed), 3)))
    return packed, samples.tobytes()


def trial(cushion, scenario, seconds, *, short_buffer=False, audio_format="wav16", music=None,
          product_profile=None):
    trim, reserve = (bridge.initial_buffer(product_profile, 350, False, audio_format)
                     if product_profile else (350, cushion // 10))
    stop = threading.Event()
    outcome = {"received": 0, "placeholders": 0, "missing": 0, "out_of_order": 0, "lag": []}
    with contextlib.ExitStack() as stack:
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        # Exercise the actual Capture process/pipe reader, conversion and queue.
        shim = Path(directory) / "capture"
        # A child interpreter does not inherit -B. Avoid creating bytecode
        # inside a signed bundle when checking the packaged runtime.
        argv = [sys.executable, "-B", str(Path(__file__).resolve()), "--synthetic-tap", scenario]
        if music is not None:
            path = Path(directory) / "programme.f32"
            path.write_bytes(music[1])
            argv.append(str(path))
        shim.write_text("#!/bin/sh\nexec " + " ".join(map(shlex.quote, argv)) + "\n")
        shim.chmod(0o700)
        pump_done = threading.Event()
        metadata_done = threading.Event()

        class TrialCapture(bridge.Capture):
            def pump(self):
                try:
                    super().pump()
                finally:
                    pump_done.set()

            def metadata(self):
                try:
                    super().metadata()
                finally:
                    metadata_done.set()

        cap = TrialCapture(SimpleNamespace(tap=shim, test_pid=None, monitor_local=True, format=audio_format))

        def close_capture():
            cap.close()
            # Termination closes both pipe writers. Let the readers see EOF
            # before releasing their descriptors or restoring trial patches.
            if not pump_done.wait(2) or not metadata_done.wait(2):
                raise RuntimeError("Synthetic capture readers did not finish")
            cap.proc.stdout.close()
            cap.proc.stderr.close()
        stack.callback(close_capture)
        if not cap.ready.wait(4):
            raise RuntimeError("The synthetic capture helper produced no audio")
        local = "127.0.0.1"
        stream = bridge.Stream(cap, SimpleNamespace(ip=local), stop, trim=trim, cushion=reserve)
        stream.configure_pacing(product_profile or ("fast" if short_buffer else "adaptive"))
        stream.allow_resume = audio_format == "wav24"
        server = bridge.RoomServer((local, 0), bridge.handler_for(stream))
        server.room_ip = local
        # server_close joins request handlers only in non-daemon mode. Wait for
        # their final pacing counters before releasing capture and returning.
        server.daemon_threads = False
        stack.callback(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        stack.callback(server.shutdown)

        def renew():
            while not stop.wait(.25):
                stream.lease.renew()
        stream.lease.renew()
        renewer = threading.Thread(target=renew)
        renewer.start()
        stack.callback(renewer.join)
        stack.callback(stop.set)
        conn = http.client.HTTPConnection(local, server.server_port, timeout=4)
        stack.callback(conn.close)
        conn.request("GET", stream.route)
        response = conn.getresponse()
        stack.callback(response.close)
        if response.status != 200 or response.read(44) != cap.wave.header:
            raise RuntimeError("WAV header verification failed")
        previous = None
        frames = 0
        if music is not None:
            phrase = music[0]
            block_size = len(cap.wave.silence)
            offsets = list(range(0, len(phrase), block_size))
        warm = stream.paced_warmup_blocks
        for index in range(warm + seconds * 100):
            block = response.read(len(cap.wave.silence))
            arrived = time.monotonic_ns()
            if len(block) != len(cap.wave.silence):
                if cap.error:
                    raise RuntimeError(f"Sender stopped after {cap.sent} live blocks: {cap.error}") from cap.error
                raise RuntimeError("Unexpected end of WAV stream")
            if index < warm:
                continue
            if music is not None:
                # Startup trims an unknown whole number of capture blocks.
                # Follow every matching alignment from the first live block.
                offsets = [offset for offset in offsets
                           if phrase.startswith(block, (offset + frames * 6) % len(phrase))]
                frames += bridge.FRAMES
                continue
            if cap.wave.bits == 24:
                # The synthetic marker uses exact PCM16-grid values. The high
                # two bytes of each signed 24-bit sample carry the same tag.
                tag = b"".join(block[i+1:i+3] for i in range(0, 39, 3))
            else:
                tag = block
            magic, *payload = TAG.unpack_from(tag)
            if magic != MAGIC:
                if block not in cap.wave.noise:
                    raise RuntimeError("Unexpected PCM marker in the live WAV payload")
                outcome["placeholders"] += 1
                continue
            sequence, stamp = struct.unpack("<IQ", bytes(payload))
            outcome["received"] += 1
            if previous is not None:
                outcome["missing"] += max(0, sequence - previous - 1)
                outcome["out_of_order"] += int(sequence <= previous)
            previous = sequence
            outcome["lag"].append((arrived - stamp) / 1e6)
        stop.set()
        with cap.lock:
            outcome.update(dropped=cap.drops, underruns=cap.underruns)
    if music is not None:
        return dict(frames=frames, exact=bool(offsets) and frames == seconds * bridge.RATE,
                    dropped=outcome["dropped"], underruns=outcome["underruns"])
    return outcome


def summary(trials):
    samples = sorted(lag for trial_result in trials for lag in trial_result["lag"])
    if not samples:
        raise RuntimeError("No stamped audio reached the renderer")
    total = {key: sum(result[key] for result in trials)
             for key in ("received", "missing", "out_of_order", "placeholders", "dropped", "underruns")}
    for label, p in (("p50_ms", .5), ("p95_ms", .95), ("p99_ms", .99), ("max_ms", 1)):
        total[label] = round(samples[math.ceil(p * len(samples)) - 1], 2)
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=4, help="live audio duration per trial (minimum 2)")
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=["clean", "jitter25", "stall70"])
    parser.add_argument("--cushions", nargs="+", type=int, choices=[80, 60, 40, 20])
    parser.add_argument("--product-profile", choices=list(bridge.MUSIC_BUFFERS),
                        help="Use the Adaptive music sender, shorter speaker buffer or protected retry")
    parser.add_argument("--music-pcm", action="store_true", help="Compare continuous stereo music byte for byte instead of inserting timing markers. Requires WAV24.")
    parser.add_argument("--short-buffer", action="store_true", help="Enable the experimental paced sender’s late-input handling")
    parser.add_argument("--format", choices=["wav16", "wav24"], default="wav16")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1 or args.seconds < 2:
        parser.error("Use at least one repeat and two seconds of live audio")
    if args.music_pcm and args.format != "wav24":
        parser.error("--music-pcm requires --format wav24")
    if args.product_profile:
        if args.format != "wav24" or args.cushions or args.short_buffer:
            parser.error("Use --product-profile with --format wav24 and no custom buffer options")
        _, reserve = bridge.initial_buffer(args.product_profile, 350, False, args.format)
        args.cushions = [reserve * 10]
    elif not args.cushions:
        args.cushions = [80, 40, 20]
    music = music_programme() if args.music_pcm else None
    results = defaultdict(list)
    by_trial = []
    rng = random.Random(48000)
    for repeat in range(1, args.repeats + 1):
        configs = [(s, c) for s in args.scenarios for c in args.cushions]
        rng.shuffle(configs)
        for scenario, cushion in configs:
            with contextlib.redirect_stdout(sys.stderr):
                result = trial(cushion, scenario, args.seconds, short_buffer=args.short_buffer,
                               audio_format=args.format, music=music, product_profile=args.product_profile)
            if args.product_profile:
                result["profile"] = args.product_profile
            if music is not None:
                row = dict(repeat=repeat, scenario=scenario, cushion_ms=cushion, **result)
                by_trial.append(row)
                continue
            results[scenario, cushion].append(result)
            row = dict(repeat=repeat, scenario=scenario, cushion_ms=cushion, **summary([result]))
            if args.product_profile:
                row["profile"] = args.product_profile
            by_trial.append(row)
            print(f"Trial {repeat}, {scenario}, {cushion} ms: p95 {row['p95_ms']} ms, "
                  f"{row['underruns']} underruns", file=sys.stderr, flush=True)

    if music is not None:
        print(json.dumps(by_trial, indent=2))
        if any(not row["exact"] or row["dropped"] or row["underruns"] for row in by_trial):
            raise SystemExit(1)
        return
    rows = [dict(scenario=s, cushion_ms=c, **summary(results[s, c]))
            for s in args.scenarios for c in args.cushions]
    if args.json:
        print(json.dumps(dict(seconds=args.seconds, repeats=args.repeats, format=args.format, short_buffer=args.short_buffer, totals=rows, trials=by_trial), indent=2))
    else:
        print("scenario   cushion     p50     p95     p99     max  received  missing  dropped  underruns  placeholders  out-of-order")
        for r in rows:
            print("{scenario:<10} {cushion_ms:>7} {p50_ms:>7.2f} {p95_ms:>7.2f} {p99_ms:>7.2f} "
                  "{max_ms:>7.2f} {received:>9} {missing:>8} {dropped:>8} {underruns:>10} "
                  "{placeholders:>13} {out_of_order:>13}".format(**r))


if __name__ == "__main__":
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--synthetic-tap" and sys.argv[2] in SCENARIOS:
        synthetic_capture(*sys.argv[2:])
    else:
        main()
