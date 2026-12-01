"""Experimental stereo packed PCM transports for isolated acoustic trials."""

import array
import contextlib
import struct
from unittest.mock import patch

from flac_live import pcm24


def pack_samples(samples, order):
    """Pack signed 24-bit values including their least significant eight bits."""
    return b"".join(sample.to_bytes(3, order, signed=True) for sample in samples)


@contextlib.contextmanager
def install(bridge, format, on_capture=None):
    """Temporarily use packed 24-bit PCM while keeping native capture and room guards."""
    if format not in ("wav24", "l24"):
        raise ValueError("Format must be wav24 or l24")
    wave = format == "wav24"
    order = "little" if wave else "big"
    block_bytes = 6 * bridge.FRAMES
    blocks = (0xffffffff - 36) // block_bytes
    data_bytes = blocks * block_bytes
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", data_bytes + 36, b"WAVE",
                         b"fmt ", 16, 1, 2, bridge.RATE, bridge.RATE * 6, 6, 24,
                         b"data", data_bytes) if wave else b""
    mime = "audio/vnd.wave;codec=1" if wave else f"audio/L24;rate={bridge.RATE};channels=2"
    original_handler = bridge.handler_for
    original_metadata = bridge.metadata

    def convert(raw):
        if on_capture:
            on_capture(raw)
        return pack_samples(array.array("i", pcm24(raw)), order)

    class PackedStream(bridge.Stream):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.route = self.route.rsplit(".", 1)[0] + (".wav" if wave else ".l24")

    def handler(stream):
        class Handler(original_handler(stream)):
            def headers_for_wave(self, head):
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(data_bytes + len(header)))
                self.send_header("Accept-Ranges", "none")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
        return Handler

    def metadata(url):
        original = original_metadata(url)
        begin = original.index('protocolInfo="') + len('protocolInfo="')
        end = original.index('"', begin)
        return original[:begin] + "http-get:*:" + ("audio/wav" if wave else mime) + ":*" + original[end:]

    noise = [pack_samples((n * 256 for n in array.array("h", block)), order)
             for block in bridge.NOISE]
    # BLOCK also sets the native-capture input stride in Capture.pump. Keep that
    # stride intact and supply the pacing loop its maximum number of 10 ms blocks.
    with patch.multiple(bridge, Stream=PackedStream, handler_for=handler, metadata=metadata,
                        pcm16=convert, SILENCE=bytes(block_bytes), NOISE=noise,
                        HEADER=header, SIZE=blocks * bridge.BLOCK):
        yield
