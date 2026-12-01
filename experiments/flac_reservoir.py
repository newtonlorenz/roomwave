"""Experimental FLAC byte-buffer probes for the isolated acoustic harness.

PADDING adds bytes without adding media time. A bounded run of verbatim frames
can cover the preroll alone or continue through a short live trial. Neither technique
changes the PCM or accelerates its clock. A receiver buffering by decoded time
or ignoring metadata may show no improvement.
"""
import array
import collections
import contextlib
from unittest.mock import patch

import flac_live

FRAMES = 480
MAX_VERBATIM_BLOCKS = 4000  # 40 s at 480 samples/frame.
PAD_CHUNK = bytes(8192)


def crc_table(width, polynomial):
    table = []
    top = 1 << (width - 1)
    mask = (1 << width) - 1
    for byte in range(256):
        crc = byte << (width - 8)
        for _ in range(8):
            crc = ((crc << 1) ^ (polynomial if crc & top else 0)) & mask
        table.append(crc)
    return table


CRC8 = crc_table(8, 0x07)
CRC16 = crc_table(16, 0x8005)


def verbatim(raw, number):
    """Fixed-block 48 kHz stereo frame; frame numbers here range from 0 to 3999."""
    samples = array.array("i", raw)
    if len(samples) != FRAMES * 2 or not 0 <= number < MAX_VERBATIM_BLOCKS:
        raise ValueError("Invalid FLAC verbatim block")
    # FLAC fixed-block sync; 16-bit block size minus one; 48 kHz rate;
    # independent stereo; 24-bit depth. For this bounded trial all frame
    # numbers are Unicode scalar values with the same 1–3 byte UTF-8 encoding.
    frame = bytearray(b"\xff\xf8\x7a\x1c")
    frame.extend(chr(number).encode("utf-8"))
    frame.extend((FRAMES - 1).to_bytes(2, "big"))
    crc = 0
    for byte in frame:
        crc = CRC8[crc ^ byte]
    frame.append(crc)
    for channel in (0, 1):
        frame.append(2)  # VERBATIM subframe, zero wasted bits.
        frame.extend(b"".join(x.to_bytes(3, "big", signed=True) for x in samples[channel::2]))
    crc = 0
    for byte in frame:
        crc = ((crc << 8) & 0xffff) ^ CRC16[(crc >> 8) ^ byte]
    return bytes(frame) + crc.to_bytes(2, "big")


class Reservoir:
    """Rewrite initial metadata and a bounded prefix of libFLAC audio frames."""

    def __init__(self, output, permitted, padding, count):
        self.output = output
        self.permitted = permitted
        self.padding = padding
        self.count = count
        self.header = bytearray()
        self.magic_seen = self.streaminfo_seen = self.audio = False
        self.pending = collections.deque()
        self.frames_in = self.frames_out = 0

    def remember(self, block):
        if self.frames_in < self.count:
            self.pending.append(block)
        self.frames_in += 1

    def send(self, data):
        if not self.permitted():
            raise OSError("FLAC stream lease ended")
        self.output.write(data)

    def metadata(self, block):
        first = not self.streaminfo_seen
        if first:
            if (block[0] & 0x7f) != 0 or len(block) != 38:
                raise ValueError("Expected 34-byte FLAC STREAMINFO")
            self.streaminfo_seen = True
        last = bool(block[0] & 0x80)
        if first and self.padding:
            self.send(bytes([block[0] & 0x7f]) + block[1:])
            self.send(bytes([1 | (0x80 if last else 0)]) + self.padding.to_bytes(3, "big"))
            for offset in range(0, self.padding, len(PAD_CHUNK)):
                self.send(PAD_CHUNK[:self.padding - offset])
        else:
            self.send(block)
        self.audio = last

    def write(self, data):
        if not self.audio:
            self.header.extend(data)
            if not self.magic_seen:
                if len(self.header) < 4:
                    return
                if self.header[:4] != b"fLaC":
                    raise ValueError("Expected native FLAC stream")
                self.send(b"fLaC")
                del self.header[:4]
                self.magic_seen = True
            while not self.audio:
                if len(self.header) < 4:
                    return
                end = 4 + int.from_bytes(self.header[1:4], "big")
                if len(self.header) < end:
                    return
                self.metadata(bytes(self.header[:end]))
                del self.header[:end]
            data = bytes(self.header)
            self.header.clear()
        if data:
            # libFLAC emits one encoded audio frame per write callback.
            if self.frames_out < self.count:
                if data[:2] != b"\xff\xf8" or not self.pending:
                    raise ValueError("Unexpected libFLAC frame boundary")
                data = verbatim(self.pending.popleft(), self.frames_out)
            self.frames_out += 1
            self.send(data)


def wrap_encoder(original, padding_bytes, verbatim_blocks):
    if not 0 <= padding_bytes <= 1024 * 1024:
        raise ValueError("Use 0–1048576 padding bytes")
    if not 0 <= verbatim_blocks <= MAX_VERBATIM_BLOCKS:
        raise ValueError("Use 0–4000 verbatim blocks (at most 40 seconds)")

    @contextlib.contextmanager
    def encode(library, output, permitted, frames):
        if frames != FRAMES:
            raise ValueError("This experiment expects 10 ms frames")
        transport = Reservoir(output, permitted, padding_bytes, verbatim_blocks)
        with original(library, transport, permitted, frames) as sink:
            class Writer:
                def write(self, block):
                    transport.remember(block)
                    sink.write(block)
            yield Writer()
    return encode


@contextlib.contextmanager
def install(bridge, on_capture=None, *, padding_bytes=65536, verbatim_blocks=0):
    """Install in a dedicated acoustic trial process, preserving the room lease."""
    encode = wrap_encoder(flac_live.encoder, padding_bytes, verbatim_blocks)
    with patch.object(flac_live, "encoder", encode), flac_live.install(bridge, on_capture):
        yield
