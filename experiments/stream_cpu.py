"""Measure live CPU cost of the 5 ms capture pipe, conversion and HTTP writer.

Run with the packaged Python, e.g. "$HOME/Applications/Roomwave.app/Contents/Resources/python"
experiments/stream_cpu.py. Requires the local v0.4.0 Git object. Each engine runs
in its own process. A separate synthetic tap replays precomputed stereo float32
samples through stdout at 200 chunks/s. The receiver runs in the parent and
verifies the entire live payload, independently of capture and sender counters.
No discovery, control, native tap, microphone or speaker is involved.
"""

import argparse
import array
import hashlib
import http.client
import importlib.util
import json
import math
from pathlib import Path
import platform
import select
import shlex
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve()
BASELINE = "63fd8ae6e11569fc0dff8231637bb8d41dec37de"
FRAMES = 240
STEP = .005


def stimulus():
    """32 chunks: 24 programme level, four quiet, two clipped and two silent."""
    samples = array.array("f")
    for chunk in range(32):
        gain = 1 if chunk < 24 else .000032 if chunk < 28 else 2.4 if chunk < 30 else 0
        for frame in range(FRAMES):
            t = (chunk * FRAMES + frame) / 48000
            for f, g in ((233, 1711), (377, 2743)):
                samples.append(gain * (.46 * math.sin(2 * math.pi * f * t)
                                       + .27 * math.sin(2 * math.pi * g * t)))
    return samples


def expected_digest(samples, bits, chunks):
    width = bits // 8
    scale = 1 << (bits - 1)
    reference = b"".join(max(-scale, min(scale - 1, round(x * scale))).to_bytes(width, "little", signed=True)
                         for x in samples)
    byte_count = FRAMES * 2 * width * chunks
    return hashlib.sha256((reference * (chunks // 32 + 1))[:byte_count]).hexdigest()


def feed(directory, chunks):
    data = (directory / "source").read_bytes()
    stride = FRAMES * 8
    blocks = [data[i:i + stride] for i in range(0, len(data), stride)]
    print(json.dumps({"message_type": "metadata", "data": {"sample_rate": 48000,
                      "channels_per_frame": 2, "encoding": "pcm_f32le"}}), file=sys.stderr, flush=True)
    sink = sys.stdout.buffer
    sink.write(bytes(stride))
    sink.flush()
    # ArrivalStream discards pre-live capture. Begin the known sequence only
    # after its real live_ready event; no arbitrary block offset in the checksum.
    with (directory / "start").open("rb", buffering=0) as gate:
        if gate.read(1) != b"1":
            return
    start = time.monotonic()
    for i in range(chunks):
        time.sleep(max(0, start + i * STEP - time.monotonic()))
        sink.write(blocks[i % len(blocks)])
        sink.flush()


def worker(source, directory, bits, chunks):
    spec = importlib.util.spec_from_file_location("bench_bridge", source)
    bridge = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = bridge
    spec.loader.exec_module(bridge)
    finished = threading.Event()
    stop = threading.Event()
    stamps = {}
    def event(kind, **fields):
        if kind == "live_ready":
            stamps["start"] = (time.process_time(), time.monotonic())
            with (directory / "start").open("wb", buffering=0) as gate:
                gate.write(b"1")
        elif kind == "stream_disconnected":
            stamps["stop"] = (time.process_time(), time.monotonic())
            finished.set()
    bridge.emit = event
    args = SimpleNamespace(format=f"wav{bits}", tap=directory / "tap", test_pid=None, monitor_local=True)
    cap = bridge.ArrivalCapture(args)
    try:
        if not cap.ready.wait(5) or cap.error:
            raise RuntimeError("Synthetic capture did not start.")
        target = SimpleNamespace(ip="127.0.0.1")
        trim, cushion = bridge.initial_buffer("immediate", 350, False, args.format)
        stream = bridge.ArrivalStream(cap, target, stop, trim, cushion)
        stream.lease.renew()
        with bridge.RoomServer((target.ip, 0), bridge.handler_for(stream)) as server:
            server.room_ip = target.ip
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .2}, daemon=True)
            thread.start()
            try:
                print(json.dumps([server.server_port, stream.route, stream.warm_blocks]), flush=True)
                deadline = time.monotonic() + chunks * STEP + 12
                while not finished.wait(.2):
                    stream.lease.renew()
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Local HTTP stream exceeded its deadline.")
            finally:
                stop.set()
                server.shutdown()
                thread.join(2)
        if cap.error or "start" not in stamps:
            raise RuntimeError(str(cap.error or "Lost stream before live audio."))
        cpu, wall = [b - a for a, b in zip(stamps["start"], stamps["stop"])]
        print(json.dumps(dict(cpu_ms=round(cpu * 1000, 3), elapsed_s=round(wall, 4),
                              percent_one_core=round(100 * cpu / wall, 3), sent=cap.sent,
                              drops=cap.drops, underruns=cap.underruns)), flush=True)
    finally:
        cap.close()


def receive(process, bits, chunks):
    if not select.select([process.stdout], [], [], 10)[0]:
        raise RuntimeError("Sender did not start.")
    port, route, warm = json.loads(process.stdout.readline())
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    digest = hashlib.sha256()
    previous = None
    gap = 0
    block_bytes = FRAMES * 2 * (bits // 8)
    try:
        conn.request("GET", route)
        response = conn.getresponse()
        header = response.read(44)
        if (response.status != 200 or header[:4] != b"RIFF" or header[8:12] != b"WAVE"
                or struct.unpack_from("<H", header, 34)[0] != bits):
            raise RuntimeError("Receiver did not get the requested WAV format.")
        expected_warmup = 2 * warm * block_bytes
        if len(response.read(expected_warmup)) != expected_warmup:
            raise RuntimeError("Truncated HTTP warmup.")
        for _ in range(chunks):
            block = response.read(block_bytes)
            now = time.monotonic()
            if previous is not None:
                gap = max(gap, now - previous)
            previous = now
            if len(block) != block_bytes:
                raise RuntimeError("Missing or short live chunk.")
            digest.update(block)
        if response.read(1):
            raise RuntimeError("Unexpected trailing audio.")
    finally:
        conn.close()
    return digest.hexdigest(), gap


def trial(engine, directory, bits, chunks, wanted):
    import os
    os.mkfifo(directory / "start", 0o600)
    tap = directory / "tap"
    tap.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, str(SCRIPT), "_feed", str(directory), str(chunks)]) + "\n")
    tap.chmod(0o700)
    cmd = [sys.executable, str(SCRIPT), "_worker", str(engine), str(directory), str(bits), str(chunks)]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) as process:
        try:
            checksum, gap = receive(process, bits, chunks)
            rest, _ = process.communicate(timeout=8)
        finally:
            if process.poll() is None:
                process.terminate()
        if process.returncode:
            raise RuntimeError("Benchmark worker failed.")
    result = json.loads(rest)
    if (checksum != wanted or result["sent"] != chunks or result["drops"] or result["underruns"] or gap >= 1):
        raise RuntimeError(f"Live integrity check failed: {result}, checksum matched={checksum == wanted}, gap={gap}")
    result.update(stereo_frames=chunks * FRAMES, sha256=checksum, max_read_gap_ms=round(1000 * gap, 2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--chunks", type=int, default=800, help="5 ms live chunks per run")
    args = parser.parse_args()
    if args.rounds < 1 or args.chunks < 2:
        parser.error("Use positive rounds and at least two live chunks.")
    samples = stimulus()
    with tempfile.TemporaryDirectory() as work:
        temp = Path(work)
        engines = {name: temp / (name + ".py") for name in ("baseline", "current")}
        engines["baseline"].write_bytes(subprocess.check_output(["git", "show", f"{BASELINE}:engine/bridge.py"], cwd=ROOT))
        engines["current"].write_bytes((ROOT / "engine/bridge.py").read_bytes())
        print(json.dumps(dict(python=platform.python_version(), arch=platform.machine(), baseline_revision=BASELINE,
                              engine_sha256={k: hashlib.sha256(v.read_bytes()).hexdigest() for k, v in engines.items()})), flush=True)
        for bits in (16, 24):
            wanted = expected_digest(samples, bits, args.chunks)
            by_version = {"baseline": [], "current": []}
            for repeat in range(args.rounds):
                order = list(engines) if repeat % 2 == 0 else list(reversed(engines))
                for version in order:
                    folder = temp / f"{bits}-{repeat}-{version}"
                    folder.mkdir()
                    (folder / "source").write_bytes(samples.tobytes())
                    row = trial(engines[version], folder, bits, args.chunks, wanted)
                    by_version[version].append(row["percent_one_core"])
                    print(json.dumps(dict(bits=bits, round=repeat + 1, engine=version, **row)), flush=True)
            medians = {v: statistics.median(values) for v, values in by_version.items()}
            print(json.dumps(dict(bits=bits, median_percent_one_core=medians,
                                  cpu_reduction_percent=round(100 * (1 - medians["current"] / medians["baseline"]), 1))), flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["_feed"]:
        feed(Path(sys.argv[2]), int(sys.argv[3]))
    elif sys.argv[1:2] == ["_worker"]:
        worker(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]))
    else:
        main()
