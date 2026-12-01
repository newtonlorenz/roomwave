#!/usr/bin/env python3
"""Measure a generated stereo programme through one process tap and two localhost HTTP streams.

Run with an experiment Python containing NumPy. Supply the verified AudioTee
executable with --tap. No room is discovered or controlled, and no microphone
is opened. The primary WAV24 path uses Roomwave's Capture and HTTP server. The
WAV16 comparison feeds the same float blocks through a pipe into the production
capture pump, converter, queue, pacing, keepalive and HTTP writer.
"""
import argparse
import collections
import dataclasses
import http.client
import json
import math
import os
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge

RATE = bridge.RATE
BLOCK = bridge.FRAMES
LEAD = 14
SEGMENT = 48 * BLOCK
SCALE = 1 << 23


def pack24(codes):
    return np.ascontiguousarray(codes.astype("<i4")).view("u1").reshape(-1, 4)[:, :3].tobytes()


def unpack(data, bits):
    if bits == 16:
        return np.frombuffer(data, dtype="<i2").astype(float).reshape(-1, 2) / 32768
    b = np.frombuffer(data, dtype="u1").reshape(-1, 3).astype("i4")
    codes = (b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16) << 8 >> 8
    return codes.reshape(-1, 2) / SCALE


def programme():
    """Deterministic independent per-channel, broadband, amplitude-modulated signals."""
    rng = np.random.default_rng(81437)
    parts, sections = [], []
    t = np.arange(SEGMENT) / RATE
    fade = np.minimum(1, np.minimum(np.arange(SEGMENT), np.arange(SEGMENT)[::-1]) / 96)
    plan = [("start", -14), ("left_only", -12), ("right_only", -12),
            ("stereo_-6", -6), ("stereo_-36", -36), ("stereo_-72", -72),
            ("stereo_-90", -90), ("stereo_-102", -102), ("end", -14)]
    for name, peak in plan:
        channels = []
        for ch in range(2):
            colour = np.convolve(rng.uniform(-1, 1, SEGMENT), [0.2, 0.45, 0.35], mode="same")
            tone = np.sin(2 * np.pi * ((173 + 104 * ch) * t + (4200 + 937 * ch) * t * t))
            y = fade * (colour * .7 + tone * (.25 + .22 * np.sin(2 * np.pi * (9 + ch) * t)))
            y *= 10 ** (peak / 20) / np.max(np.abs(y))
            channels.append(y)
        if name in ("start", "end"):
            channels[1] = channels[0]
        if name.endswith("_only"):
            channels[1 if name == "left_only" else 0] = np.zeros(SEGMENT)
        parts.append(np.rint(np.column_stack(channels) * SCALE).astype("i4"))
        sections.append((name, (len(parts) - 1) * SEGMENT, len(parts) * SEGMENT))
    return np.concatenate(parts), sections


def db(ratio):
    return round(20 * math.log10(ratio), 2) if ratio > 0 else None  # null means exact zero


def rms(values):
    return float(np.sqrt(np.mean(np.square(values))))


def anchor(recorded, template):
    """Normalised FFT correlation finds the unique stereo-common start marker."""
    y = recorded.mean(axis=1)
    x = template.mean(axis=1)
    if len(y) < len(x) or not np.isfinite(y).all():
        raise ValueError("Missing or non-finite recording")
    n = 1 << (len(y) + len(x) - 2).bit_length()
    corr = np.fft.irfft(np.fft.rfft(y, n) * np.fft.rfft(x[::-1], n), n)[len(x)-1:len(y)]
    power = np.concatenate(([0.0], np.cumsum(y * y)))
    divisor = np.sqrt(np.maximum(0, power[len(x):] - power[:-len(x)]) * np.dot(x, x))
    scores = np.divide(corr, divisor, out=np.zeros_like(corr), where=divisor > np.dot(x, x) * .001)
    at = int(np.argmax(scores))
    if scores[at] < .8:
        raise ValueError("Start marker absent, clipped, or inconsistent")
    return at, round(float(scores[at]), 6)


def fractional_metrics(source, measured):
    """Estimate fractional delay in the 300 Hz–10 kHz band after integer alignment.

    Use a common Hann window and the slope of cross-spectrum phase. Fitting a
    single delay leaves gain errors and non-linear distortion in the residual.
    The fixed-alignment errors and integer slip counts are always reported too.
    """
    taper = np.hanning(len(source))
    omega = 2 * np.pi * np.fft.rfftfreq(len(source))
    mask = (omega >= 2 * np.pi * 300 / RATE) & (omega <= 2 * np.pi * 10000 / RATE)
    w = omega[mask]
    x = np.fft.rfft(taper * source)[mask]
    y = np.fft.rfft(taper * measured)[mask]
    cross = y * x.conj()
    weight = np.abs(cross)
    frac = float(np.sum(w * np.angle(cross) * weight) / np.sum(w * w * weight))
    diff = y - x * np.exp(1j * w * frac)
    return frac, float(np.sum(abs(diff) ** 2)), float(np.sum(abs(x) ** 2))


def wire_errors(native, decoded, sections, offset, fmt):
    """Independent sample/keepalive prediction, at whole transport block boundaries."""
    scale = 1 << (fmt.bits - 1)
    target = np.clip(np.rint(native * scale), -scale, scale - 1) / scale
    measured = decoded[offset:offset + len(native)]
    out = {}
    for name, begin, end in sections:
        error = measured[begin:end] - native[begin:end]
        out[name] = {
            "native_quantised_exact_pct": round(float(np.mean(measured[begin:end] == target[begin:end])) * 100, 4),
            "native_to_wire_error_rms_dbfs": db(rms(error)),
            "native_to_wire_error_to_signal_db": db(rms(error) / rms(native[begin:end]))
            if rms(native[begin:end]) > 0 else None,
        }
    first = ((offset + BLOCK - 1) // BLOCK) * BLOCK
    keepalives = mismatches = blocks = 0
    for pos in range(first, offset + len(native) - BLOCK + 1, BLOCK):
        expected = target[pos - offset:pos - offset + BLOCK]
        if not np.any(native[pos - offset:pos - offset + BLOCK]):
            expected = unpack(fmt.noise[(pos // BLOCK) % len(fmt.noise)], fmt.bits)
            keepalives += 1
        mismatches += int(np.any(decoded[pos:pos + BLOCK] != expected))
        blocks += 1
    return out, {"full_programme_blocks": blocks, "predicted_keepalives": keepalives,
                 "blocks_differing_from_quantiser_or_keepalive": mismatches}


def measure(reference, sections, recorded, bits=None):
    """Report errors at one fixed alignment; local matching diagnoses slips without correcting them."""
    at, confidence = anchor(recorded, reference[:4096])
    if len(recorded) < at + len(reference):
        raise ValueError("Recording ended before the complete programme")
    decoded = recorded[at:at + len(reference)]
    report = {}
    lag_limit = BLOCK * 2
    for name, begin, end in sections:
        x = reference[begin:end]
        y = decoded[begin:end]
        error = y - x
        row = {"rms_error_dbfs": db(rms(error)), "peak_error_dbfs": db(float(np.max(np.abs(error)))),
               "error_to_signal_db": db(rms(error) / rms(x)), "exact_sample_pct": round(float(np.mean(x == y)) * 100, 4)}
        channel = int(np.argmax(np.sum(x * x, axis=0)))
        if name.endswith("_only"):
            row["opposite_to_driven_db"] = db(rms(y[:, 1 - channel]) / max(rms(y[:, channel]), 1e-30))
            interior = y[BLOCK:-BLOCK]
            row["interior_opposite_to_driven_db"] = db(rms(interior[:, 1 - channel]) /
                                                        max(rms(interior[:, channel]), 1e-30))
            row["interior_opposite_nonzero_samples"] = int(np.count_nonzero(interior[:, 1 - channel]))
        weights = np.sum(x * y, axis=0) / np.maximum(np.sum(x * x, axis=0), 1e-30)
        row["gain_db"] = [db(float(g)) if g > 0 else None for g in weights]

        # A peak narrower than two quantisation steps cannot reliably identify
        # a timing slip. Still report its level and sample error above.
        if bits and np.max(np.abs(x)) < 2 / (1 << (bits - 1)):
            row["timing"] = {"status": "below_two_lsb_peak"}
        else:
            lags, fractional_lags, unmatched = [], [], 0
            residual_power = source_power = 0.0
            for i in range(begin + lag_limit, end - lag_limit - BLOCK + 1, BLOCK):
                xx = reference[i:i + BLOCK, channel]
                span = decoded[i - lag_limit:i + lag_limit + BLOCK, channel]
                p = np.concatenate(([0.0], np.cumsum(span * span)))
                norm = np.sqrt(np.maximum(0, p[BLOCK:] - p[:-BLOCK]) * (xx @ xx))
                cor = np.correlate(span, xx)
                score = np.divide(cor, norm, out=np.zeros_like(cor), where=norm > 1e-25)
                j = int(np.argmax(score))
                if score[j] < .80:
                    unmatched += 1
                else:
                    lag = j - lag_limit
                    lags.append(lag)
                    frac, err, power = fractional_metrics(xx, span[j:j + BLOCK])
                    fractional_lags.append(lag - frac)
                    residual_power += err
                    source_power += power
            row["timing"] = {"status": "measured", "matched": len(lags), "unmatched": unmatched,
                             "samples_offset": sorted(set(lags)),
                             "median_fractional_offset_samples": round(float(np.median(fractional_lags)), 4) if lags else None,
                             "delay_corrected_300hz_10khz_error_db": db(math.sqrt(residual_power / source_power))
                             if source_power > 0 else None}
        report[name] = row
    return {"start_index": at, "start_correlation": confidence, "sections": report}


class MirroredCapture(bridge.Capture):
    """An independent PCM16 queue sharing the primary tap's native input."""
    def __init__(self):
        self.wave = bridge.wave_format("wav16")
        self.queue = collections.deque(maxlen=24)
        self.lock = threading.Lock()
        self.target = 8
        self.live = False
        self.drops = self.underruns = self.sent = 0

        self.error = None
        self.last_capture = 0.0
        self.format_seen = threading.Event()
        self.format_seen.set()
        self.ready = threading.Event()
        read_fd, write_fd = os.pipe()
        self.proc = SimpleNamespace(stdout=os.fdopen(read_fd, "rb", buffering=0))
        self.input = os.fdopen(write_fd, "wb", buffering=0)
        self.worker = threading.Thread(target=self.pump, daemon=True)
        self.worker.start()

    def append(self, raw):
        remaining = memoryview(raw)
        while remaining:
            remaining = remaining[self.input.write(remaining):]

    def close(self):
        self.input.close()
        self.worker.join(2)
        self.proc.stdout.close()


class LocalReceiver:
    def __init__(self, cap, stop):
        self.stop = stop
        self.stream = bridge.Stream(cap, SimpleNamespace(ip="127.0.0.1"), stop, 350, 8)
        self.stream.lease.renew()
        self.server = bridge.RoomServer(("127.0.0.1", 0), bridge.handler_for(self.stream))
        self.server.room_ip = "127.0.0.1"
        self.data = bytearray()
        self.error = None
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.server_thread.start()
        self.reader.start()

    def read(self):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request("GET", self.stream.route)
            response = conn.getresponse()
            if response.status != 200 or response.read(44) != self.stream.wave.header:
                raise RuntimeError("Unexpected HTTP WAV stream")
            size = BLOCK * 2 * self.stream.wave.bits // 8
            while not self.stop.is_set():
                block = response.read(size)
                if len(block) != size:
                    if not self.stop.is_set():
                        raise RuntimeError("Partial HTTP audio block")
                    break
                self.data.extend(block)
        except Exception as exc:
            self.error = str(exc)
        finally:
            conn.close()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.reader.join(4)
        self.server_thread.join(2)


def kill(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def run(tap):
    if not tap.is_file():
        raise ValueError("AudioTee executable missing")
    codes, sections = programme()
    native = bytearray()
    second = MirroredCapture()
    primary_format = bridge.wave_format("wav24")
    def observe(raw):
        native.extend(raw)
        second.append(raw)
        return primary_format.encode(raw)
    observed = dataclasses.replace(primary_format, encode=observe)
    stop = threading.Event()
    streams = []
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "stereo.wav"
        with wave.open(str(source), "wb") as w:
            w.setparams((2, 3, RATE, 0, "NONE", "not compressed"))
            w.writeframes(bytes(LEAD * RATE * 6) + pack24(codes) + bytes(3 * RATE * 6))
        begin = time.monotonic()
        player = subprocess.Popen(["/usr/bin/afplay", str(source)])
        primary = None
        try:
            args = SimpleNamespace(format="wav24", recover=False, tap=tap, test_pid=player.pid, monitor_local=False)
            with patch.object(bridge, "wave_format", return_value=observed):
                primary = bridge.Capture(args)
            if not primary.ready.wait(3.0):
                primary.check()
                raise RuntimeError("Tap failed to deliver frames during the silent lead")
            for cap in (primary, second):
                streams.append(LocalReceiver(cap, stop))
            while time.monotonic() - begin < LEAD + len(codes) / RATE + 1.0:
                primary.check()
                if player.poll() is not None:
                    raise RuntimeError("Test player exited early")
                for receiver in streams:
                    if receiver.error:
                        raise RuntimeError(receiver.error)
                    receiver.stream.lease.renew()
                if time.monotonic() - begin >= LEAD - 1 and not all(s.stream.live for s in streams):
                    raise RuntimeError("Streams were not ready during the silent lead")
                time.sleep(.025)
        finally:
            # End the source while its process-only mute is still in force.
            kill(player)
            stop.set()
            for receiver in streams:
                receiver.close()
            if primary:
                primary.close()
            second.close()
    reference = codes.astype(float) / SCALE
    original = np.frombuffer(native, "<f4").astype(float).reshape(-1, 2)
    result = {"sample_rate": RATE, "programme_frames": len(codes), "native": measure(reference, sections, original)}
    nat_at = result["native"]["start_index"]
    actual = original[nat_at:nat_at + len(codes)]
    for receiver, cap in zip(streams, (primary, second)):
        bits = cap.wave.bits
        output = unpack(receiver.data, bits)
        measured = measure(reference, sections, output, bits)
        offset = measured["start_index"]
        metrics, measured["wire_validation"] = wire_errors(actual, output, sections, offset, cap.wave)
        for name, row in metrics.items():
            measured["sections"][name].update(row)
        measured["queue"] = {"sent": cap.sent, "underruns": cap.underruns, "drops": cap.drops}
        result[f"http_wav{bits}"] = measured
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tap", required=True, type=Path)
    opt = parser.parse_args()
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    # Reserve stdout for the machine-readable result.
    with patch.object(bridge, "emit", lambda *_args, **_kwargs: None):
        result = run(opt.tap)
    print(json.dumps(result, indent=2, allow_nan=False))
