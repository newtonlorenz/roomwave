#!/usr/bin/env python3
"""Measure a paced 48 kHz stereo WAV or FLAC stream entirely in local pipes.

Requires ffmpeg and ffprobe on PATH for this experiment only. No audio devices,
network access or recorded material. Timing starts at each synthetic 10 ms input
block's submission. A checkpoint completes when all its samples are available.
"""
import argparse
import array
import contextlib
import bisect
import json
import math
import os
import random
import shutil
import statistics
import struct
import subprocess
import threading
import time

RATE = 48000
CHUNK = 480
FFMPEG = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
PROBE = ["-probesize", "32", "-analyzeduration", "1", "-max_probe_packets", "1"]


def source(seconds):
    rng = random.Random(13579)
    s24 = bytearray()
    s16 = bytearray()
    for i in range(RATE * seconds):
        for hz in (521, 937):
            # Unequal stereo tones plus low-bit noise exercise all 24 bits.
            sample = round(0.7 * 8388607 * math.sin(i * 2 * math.pi * hz / RATE)) + rng.randrange(-128, 128)
            s24.extend(sample.to_bytes(3, "little", signed=True))
            s16.extend((sample >> 8).to_bytes(2, "little", signed=True))
    return bytes(s24), bytes(s16)


def wave_header(size):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + size, b"WAVE", b"fmt ",
                       16, 1, 2, RATE, RATE * 4, 4, 16, b"data", size)


def read_chunks(stream, consume, errors):
    try:
        while True:
            data = os.read(stream.fileno(), 65536)
            if not data:
                break
            consume(data, time.perf_counter())
    except Exception as exc:
        errors.append(str(exc))


def write(stream, data):
    while data:
        count = os.write(stream.fileno(), data)
        data = data[count:]


def median(values):
    return round(statistics.median(values), 2) if values else None


def stats(values):
    ordered = sorted(values)
    if not ordered:
        return None
    return {"n": len(ordered), "p50_ms": median(ordered),
            "p95_ms": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 2),
            "max_ms": round(ordered[-1], 2)}


def checkpoints(offsets, times, byte_ends, submissions, eof):
    """Match media checkpoints to the pipe read which completed their bytes."""
    arrival = [times[bisect.bisect_left(offsets, end)] for end in byte_ends]
    # Compare steady-state checks only after one second and before input EOF.
    values = [(at - start) * 1000 for at, start in zip(arrival[100:], submissions[100:]) if at < eof]
    return arrival, stats(values)


def trial(kind, frame_size, pcm, backend):
    wave = kind == "wav16"
    sample_bytes = 4 if wave else 6
    width = CHUNK * sample_bytes
    direct = backend == "libflac" and not wave
    if direct:
        from flac_live import EncoderLibrary, encoder as native_encoder
        library = EncoderLibrary()
        if len(pcm) % (frame_size * sample_bytes):
            raise ValueError("This duration must contain an integer number of libFLAC frames")
        # Prepare the int32 containers before timing, as the CLI inputs are also
        # prepared before timing. Signed 24-bit precision is unchanged.
        containers = array.array("i", (int.from_bytes(pcm[i:i + 3], "little", signed=True)
                                      for i in range(0, len(pcm), 3))).tobytes()
    errors, submitted = [], []
    encoded = bytearray()
    decoded = bytearray()
    enc_offset, enc_time, dec_offset, dec_time = [], [], [], []
    demux = ["-f", "wav"] if wave else ["-f", "flac", "-raw_packet_size", "256"]
    decoder_command = FFMPEG + PROBE + demux + ["-threads", "1", "-i", "pipe:0", "-map", "0:a:0",
        "-c:a", "pcm_s16le" if wave else "pcm_s24le", "-flush_packets", "1",
        "-f", "s16le" if wave else "s24le", "pipe:1"]
    if not wave and backend in ("flac", "libflac"):
        decoder_command = ["stdbuf", "-i", "0", "-o", "0", "flac", "-d", "-s", "-c",
                           "--force-raw-format", "--endian=little", "--sign=signed", "-"]
    decoder = subprocess.Popen(decoder_command,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    encoder = None

    def store_pcm(data, stamp):
        decoded.extend(data)
        dec_offset.append(len(decoded))
        dec_time.append(stamp)

    def transfer(data, stamp):
        encoded.extend(data)
        enc_offset.append(len(encoded))
        enc_time.append(stamp)
        write(decoder.stdin, data)

    def worker(stream, consume):
        thread = threading.Thread(target=read_chunks, args=(stream, consume, errors), daemon=True)
        thread.start()
        return thread

    def wait_worker(thread):
        thread.join(timeout=10)
        if thread.is_alive():
            raise RuntimeError("pipe stalled")

    stack = contextlib.ExitStack()
    try:
        sink = worker(decoder.stdout, store_pcm)
        if direct:
            class PipeSink:
                def write(self, data):
                    transfer(data, time.perf_counter())
            native = stack.enter_context(native_encoder(library, PipeSink(), lambda: True, frame_size))
            frames_sent = 0
        elif not wave:
            encoder_command = FFMPEG + PROBE + ["-f", "s24le", "-sample_rate", str(RATE),
                "-ch_layout", "stereo", "-i", "pipe:0", "-map", "0:a:0", "-c:a", "flac",
                "-compression_level", "0", "-frame_size", str(frame_size),
                "-bits_per_raw_sample", "24", "-metadata_header_padding", "0",
                "-flush_packets", "1", "-f", "flac", "pipe:1"]
            if backend == "flac":
                encoder_command = ["stdbuf", "-i", "0", "-o", "0", "flac", "-s", "-0",
                    "-b", str(frame_size), "-c", "--force-raw-format", "--endian=little",
                    "--sign=signed", "--channels=2", "--bps=24", "--sample-rate=48000",
                    "--no-padding", "--no-seektable", "-"]
            encoder = subprocess.Popen(encoder_command,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
            relay = worker(encoder.stdout, transfer)
        else:
            transfer(wave_header(len(pcm)), time.perf_counter())
        start = time.perf_counter()
        for i in range(0, len(pcm), width):
            due = start + i / (RATE * sample_bytes)
            time.sleep(max(0, due - time.perf_counter()))
            stamp = time.perf_counter()
            submitted.append(stamp)
            block = pcm[i:i + width]
            if wave:
                transfer(block, stamp)
            elif direct:
                frames_ready = (i + width) // sample_bytes
                while frames_ready - frames_sent >= frame_size:
                    end = frames_sent + frame_size
                    native.write(containers[frames_sent * 8:end * 8])
                    frames_sent = end
            else:
                write(encoder.stdin, block)
        time.sleep(max(0, start + len(pcm) / (RATE * sample_bytes) - time.perf_counter()))
        eof = time.perf_counter()
        stack.close()
        if encoder:
            encoder.stdin.close()
            wait_worker(relay)
            if encoder.wait(timeout=10):
                raise RuntimeError(encoder.stderr.read().decode())
        decoder.stdin.close()
        wait_worker(sink)
        if decoder.wait(timeout=10):
            raise RuntimeError(decoder.stderr.read().decode())
        if errors or decoded != pcm:
            raise RuntimeError(f"Pipe errors {errors}; identical PCM: {decoded == pcm}, decoded bytes {len(decoded)}")
    finally:
        stack.close()
        for proc in (encoder, decoder):
            if proc:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    pipe.close()

    ends = list(range(width, len(pcm) + 1, width))
    if wave:
        encoded_ends = [44 + x for x in ends]
        first_frame_end = encoded_ends[0]
        actual_frame = None
    else:
        # ffprobe locates *complete* encoded frames, excluding stream headers.
        probe = subprocess.run(["ffprobe", "-v", "error", "-f", "flac", "-show_packets",
            "-show_streams", "-show_entries", "packet=pos,size,duration:stream=bits_per_raw_sample,time_base",
            "-of", "json", "pipe:0"], input=encoded, capture_output=True, check=True)
        report = json.loads(probe.stdout)
        stream = report["streams"][0]
        if stream["bits_per_raw_sample"] != "24" or stream["time_base"] != "1/48000":
            raise RuntimeError("Unexpected precision or timing")
        packet_ends, frame_ends = [], []
        samples = 0
        for packet in report["packets"]:
            samples += int(packet["duration"])
            packet_ends.append(samples)
            frame_ends.append(int(packet["pos"]) + int(packet["size"]))
        first_frame_end = frame_ends[0]
        actual_frame = int(report["packets"][0]["duration"])
        if actual_frame != frame_size or samples != len(pcm) // sample_bytes:
            raise RuntimeError("Unexpected FLAC frame duration or sample count")
        encoded_ends = [frame_ends[bisect.bisect_left(packet_ends, x // sample_bytes)] for x in ends]

    enc_arrival, enc_steady = checkpoints(enc_offset, enc_time, encoded_ends, submitted, eof)
    dec_arrival, dec_steady = checkpoints(dec_offset, dec_time, ends, submitted, eof)
    return {
        "format": kind, "backend": "pcm/ffmpeg" if wave else backend, "frame_samples": actual_frame, "bit_exact": True,
        "encoded_kbit_s": round(len(encoded) * 8 / (len(pcm) / (sample_bytes * RATE)) / 1000, 2),
        "first_encoded_frame_ms": round((enc_time[bisect.bisect_left(enc_offset, first_frame_end)] - submitted[0]) * 1000, 2),
        "first_decoded_pcm_ms": round((dec_time[0] - submitted[0]) * 1000, 2),
        "decoded_p50_by_second_ms": [median([(at - sent) * 1000
            for at, sent in zip(dec_arrival[i:i + 100], submitted[i:i + 100]) if at < eof])
            for i in range(0, len(submitted), 100)],
        "first_encoded_10ms_ms": round((enc_arrival[0] - submitted[0]) * 1000, 2),
        "first_decoded_10ms_ms": round((dec_arrival[0] - submitted[0]) * 1000, 2),
        "encoded_steady": enc_steady, "decoded_steady": dec_steady,
        "decoded_before_eof_pct": round(sum(t < eof for t in dec_arrival) * 100 / len(ends), 1),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["ffmpeg", "flac", "libflac"], default="ffmpeg",
                        help="ffmpeg or stdbuf/flac CLI; libflac uses the experimental callback encoder with stdbuf/flac decoder")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=4)
    parser.add_argument("--frames", type=int, nargs="+", default=[192, 480, 960])
    args = parser.parse_args()
    if args.trials < 1 or args.seconds < 2:
        parser.error("Use at least one trial of two seconds or more")
    if not all(shutil.which(x) for x in ("ffmpeg", "ffprobe")):
        parser.error("Install ffmpeg including ffprobe to run this experiment")
    if args.backend in ("flac", "libflac") and not all(shutil.which(x) for x in ("flac", "stdbuf")):
        parser.error("The flac backend requires flac and stdbuf")
    s24, s16 = source(args.seconds)
    for i in range(args.trials):
        for kind, frame in [("wav16", None)] + [("flac24", n) for n in args.frames]:
            result = trial(kind, frame, s16 if kind == "wav16" else s24, args.backend)
            print(json.dumps({"trial": i + 1, **result}), flush=True)


if __name__ == "__main__":
    main()
