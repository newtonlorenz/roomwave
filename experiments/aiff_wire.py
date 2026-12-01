"""Live, uncompressed stereo AIFF for isolated acoustic trials on a selected room."""

from contextlib import contextmanager
import struct
from unittest.mock import patch


MIME = "audio/x-aiff"


def header(bits, frames):
    """AIFF 1.3 COMM and SSND, zero sound-data offset, 48,000 Hz extended-80."""
    if bits not in (16, 24) or frames < 0:
        raise ValueError("Expected 16- or 24-bit stereo and a nonnegative frame count")
    sound_bytes = frames * 2 * (bits // 8)
    # Extended-80 stores an explicit integer bit in its 64-bit significand.
    rate = struct.pack(">HQ", 16383 + 15, 48000 << (63 - 15))
    # SSND length excludes its alignment pad. Stereo PCM always ends on an even byte.
    form_size = 46 + sound_bytes + (sound_bytes & 1)
    if form_size > 0xffffffff:
        raise ValueError("Audio exceeds AIFF size limit")
    return (struct.pack(">4sI4s4sIHIH", b"FORM", form_size, b"AIFF", b"COMM",
                        18, 2, frames, bits) + rate
            + struct.pack(">4sIII", b"SSND", 8 + sound_bytes, 0, 0))


def big_endian(data, width):
    """Reverse each native little-endian PCM sample without altering its value."""
    result = bytearray(len(data))
    for byte in range(width):
        result[byte::width] = data[width - 1 - byte::width]
    return bytes(result)


@contextmanager
def install(bridge, format, on_capture=None):
    if format not in ("aiff16", "aiff24"):
        raise ValueError("Choose aiff16 or aiff24")
    bits = 16 if format == "aiff16" else 24
    width = bits // 8
    native = bridge.wave_format("wav16" if bits == 16 else "wav24")
    block_bytes = 2 * width * bridge.FRAMES
    blocks = (0xffffffff - 46) // block_bytes
    prefix = header(bits, blocks * bridge.FRAMES)

    def convert(raw):
        if on_capture:
            on_capture(raw)
        return big_endian(native.encode(raw), width)

    aiff = bridge.WaveFormat(bits, convert, prefix, bytes(block_bytes),
                             tuple(big_endian(block, width) for block in native.noise),
                             blocks, len(prefix) + blocks * block_bytes)
    original_handler = bridge.handler_for
    original_metadata = bridge.metadata

    class AiffStream(bridge.Stream):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.route = self.route.rsplit(".", 1)[0] + ".aiff"

    def handler(stream):
        class Handler(original_handler(stream)):
            def headers_for_wave(self, head):
                self.send_response(200)
                self.send_header("Content-Type", MIME)
                self.send_header("Content-Length", str(aiff.content_length))
                self.send_header("Accept-Ranges", "none")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
        return Handler

    def metadata(url, protocol=None):
        return original_metadata(url, f"http-get:*:{MIME}:*")

    # The per-session format supplies native capture conversion and presentation.
    # Room resolution, topology checks, token gate, pacing and teardown stay in bridge.
    with patch.multiple(bridge, wave_format=lambda name="wav16": aiff, Stream=AiffStream,
                        handler_for=handler, metadata=metadata):
        yield
