"""Measure the production capture-to-WAV path on loopback with synthetic 48 kHz PCM.

Run: python3 experiments/latency.py --repeats 3 --seconds 4
Use --json for machine-readable pooled results and individual trial statistics.

Each 10 ms block carries its synthetic sample-completion time and sequence number.
The local renderer reads the same HTTP WAV stream that a speaker would fetch.
No audio device, speaker, network discovery, microphone or acoustic measurement is used.
Jitter25 holds every 100th capture delivery by 25 ms; stall70 holds it by 70 ms.
Delayed blocks are delivered in order when capture resumes. All profiles use the
same 350 ms startup trim. Startup, the first 260 keepalive blocks, and the 10 ms
acquisition span of each timestamped block are excluded from the steady-state lag.
Percentiles pool all marked blocks across repeats (nearest rank). Missing counts
gaps between received sequence numbers. Placeholders count live ticks filled with
keepalive instead of captured PCM. Neither count includes expected startup trim.
"""

import argparse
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

SCENARIOS = {"clean": 0, "jitter25": 25, "stall70": 70}
# Low-amplitude exact-grid markers survive both original and full-range PCM quantisers.
MAGIC = 4096
TAG = struct.Struct("<h12h")
FLOAT_TAG = struct.Struct("<13f")
TICK_NS = 10_000_000


def synthetic_capture(scenario):
    print(json.dumps({"message_type": "metadata", "data": {"sample_rate": 48000,
          "channels_per_frame": 2, "encoding": "pcm_f32le"}}), file=sys.stderr, flush=True)
    padding = bytes(bridge.BLOCK * 2 - FLOAT_TAG.size)
    start = time.monotonic_ns()
    sequence = 0
    while True:
        stamp = start + sequence * TICK_NS
        # The input clock keeps running while the software delivering blocks stalls.
        delay_ms = SCENARIOS[scenario] if sequence >= 350 and sequence % 100 == 50 else 0
        wait = (stamp + delay_ms * 1_000_000 - time.monotonic_ns()) / 1e9
        if wait > 0:
            time.sleep(wait)
        payload = struct.pack("<IQ", sequence, stamp)
        marker = FLOAT_TAG.pack(MAGIC / 32768, *(value / 32768 for value in payload))
        sys.stdout.buffer.write(marker + padding)
        sys.stdout.buffer.flush()
        sequence += 1


def trial(cushion, scenario, seconds):
    stop = threading.Event()
    outcome = {"received": 0, "placeholders": 0, "missing": 0, "out_of_order": 0, "lag": []}
    with contextlib.ExitStack() as stack:
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        # Exercise the actual Capture process/pipe reader, conversion and queue.
        shim = Path(directory) / "capture"
        argv = [sys.executable, str(Path(__file__).resolve()), "--synthetic-tap", scenario]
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

        cap = TrialCapture(SimpleNamespace(tap=shim, test_pid=None, monitor_local=True))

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
        stream = bridge.Stream(cap, SimpleNamespace(ip=local), stop, trim=350, cushion=cushion // 10)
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
        if response.status != 200 or response.read(44) != bridge.HEADER:
            raise RuntimeError("WAV header verification failed")
        previous = None
        for index in range(260 + seconds * 100):
            block = response.read(bridge.BLOCK)
            arrived = time.monotonic_ns()
            if len(block) != bridge.BLOCK:
                raise RuntimeError("Unexpected end of WAV stream")
            if index < 260:
                continue
            magic, *payload = TAG.unpack_from(block)
            if magic != MAGIC:
                if block not in bridge.NOISE:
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
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument("--cushions", nargs="+", type=int, choices=[80, 60, 40, 20], default=[80, 40, 20])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1 or args.seconds < 2:
        parser.error("Use at least one repeat and two seconds of live audio")
    results = defaultdict(list)
    by_trial = []
    rng = random.Random(48000)
    for repeat in range(1, args.repeats + 1):
        configs = [(s, c) for s in args.scenarios for c in args.cushions]
        rng.shuffle(configs)
        for scenario, cushion in configs:
            with contextlib.redirect_stdout(sys.stderr):
                result = trial(cushion, scenario, args.seconds)
            results[scenario, cushion].append(result)
            row = dict(repeat=repeat, scenario=scenario, cushion_ms=cushion, **summary([result]))
            by_trial.append(row)
            print(f"Trial {repeat}, {scenario}, {cushion} ms: p95 {row['p95_ms']} ms, "
                  f"{row['underruns']} underruns", file=sys.stderr, flush=True)

    rows = [dict(scenario=s, cushion_ms=c, **summary(results[s, c]))
            for s in args.scenarios for c in args.cushions]
    if args.json:
        print(json.dumps(dict(seconds=args.seconds, repeats=args.repeats, totals=rows, trials=by_trial), indent=2))
    else:
        print("scenario   cushion     p50     p95     p99     max  received  missing  dropped  underruns  placeholders  out-of-order")
        for r in rows:
            print("{scenario:<10} {cushion_ms:>7} {p50_ms:>7.2f} {p95_ms:>7.2f} {p99_ms:>7.2f} "
                  "{max_ms:>7.2f} {received:>9} {missing:>8} {dropped:>8} {underruns:>10} "
                  "{placeholders:>13} {out_of_order:>13}".format(**r))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--synthetic-tap" and sys.argv[2] in SCENARIOS:
        synthetic_capture(sys.argv[2])
    else:
        main()
