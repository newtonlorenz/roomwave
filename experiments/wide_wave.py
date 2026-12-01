"""Experimental WAV with 32-bit integer or IEEE float samples at the native rate."""
import array
import math
import struct
from contextlib import contextmanager, ExitStack
from unittest.mock import patch


def encode(raw, floating):
    samples = array.array("f", raw)
    if floating:
        if all(math.isfinite(x) and -1 <= x <= 1 for x in samples):
            return bytes(raw)
        return array.array("f", (0 if math.isnan(x) else max(-1, min(1, x)) for x in samples)).tobytes()
    return array.array("i", (0 if math.isnan(x) else round(max(-1, min(1 - 2**-31, x)) * 2**31)
                             for x in samples)).tobytes()


def header(frames, floating):
    size = frames * 8
    fmt = struct.pack("<HHIIHH", 3 if floating else 1, 2, 48000, 384000, 8, 32)
    if floating:
        fmt += b"\0\0"  # WAVEFORMATEX, cbSize = 0
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt
    if floating:
        body += b"fact" + struct.pack("<II", 4, frames)
    body += b"data" + struct.pack("<I", size)
    return b"RIFF" + struct.pack("<I", len(body) + size) + body


@contextmanager
def install(bridge, name, on_capture):
    if name not in ("wav32", "float32"):
        raise ValueError("Expected a 32-bit WAV format")
    floating = name == "float32"
    blocks = (0xffffffff - 64) // (bridge.FRAMES * 8)
    prefix = header(bridge.FRAMES * blocks, floating)
    noise = [encode(array.array("f", (x / 32768 for x in array.array("h", block))).tobytes(), floating)
             for block in bridge.NOISE]

    def convert(raw):
        on_capture(raw)
        return encode(raw, floating)
    wave = bridge.WaveFormat(32, convert, prefix, bytes(bridge.FRAMES * 8), noise, blocks,
                             len(prefix) + blocks * bridge.FRAMES * 8)
    original_handler = bridge.handler_for
    original_metadata = bridge.metadata

    class Stream(bridge.Stream):
        def __init__(self, *args):
            super().__init__(*args)
            self.route = self.route.rsplit(".", 1)[0] + ".wav"

    def handler(stream):
        class Handler(original_handler(stream)):
            def headers_for_wave(self, head):
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(wave.content_length))
                self.send_header("Accept-Ranges", "none")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
        return Handler

    with ExitStack() as stack:
        stack.enter_context(patch.object(bridge, "wave_format", lambda *unused: wave))
        stack.enter_context(patch.object(bridge, "Stream", Stream))
        stack.enter_context(patch.object(bridge, "handler_for", handler))
        stack.enter_context(patch.object(bridge, "metadata", lambda url: original_metadata(url, "http-get:*:audio/wav:*")))
        yield
