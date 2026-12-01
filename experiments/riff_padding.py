"""Experimental WAV24 with a 16 or 64 KiB RIFF JUNK payload ahead of the PCM.

The JUNK chunk's eight-byte identifier/length prefix is in addition to the
requested payload. The sender writes the complete header before normal paced
warm-up and live output. The extra bytes represent no audio or elapsed time.
"""

from contextlib import contextmanager
from dataclasses import replace
import struct
from unittest.mock import patch


PAYLOAD_SIZES = (16 * 1024, 64 * 1024)


def padded_format(base, padding_bytes):
    if padding_bytes not in PAYLOAD_SIZES:
        raise ValueError("Choose a 16 or 64 KiB JUNK payload")
    if (base.bits != 24 or len(base.header) != 44 or base.header[36:40] != b"data"
            or base.header[8:16] != b"WAVEfmt "):
        raise ValueError("A standard 24-bit PCM WAV header is required")

    junk = struct.pack("<4sI", b"JUNK", padding_bytes) + bytes(padding_bytes)
    header_bytes = len(base.header) + len(junk)
    block_bytes = len(base.silence)
    # Keep both the HTTP resource and its RIFF chunk below four GiB. Shrink
    # only the advertised maximum duration, ending on a whole 10 ms block.
    blocks = min(base.blocks, (0xffffffff - header_bytes) // block_bytes)
    data_bytes = blocks * block_bytes
    total = header_bytes + data_bytes
    header = (b"RIFF" + struct.pack("<I", total - 8) + base.header[8:36]
              + junk + b"data" + struct.pack("<I", data_bytes))
    return replace(base, header=header, blocks=blocks, content_length=total)


@contextmanager
def install(bridge, padding_bytes):
    """Enclose the entire trial in an isolated process; WAV16 recovery stays intact."""
    if padding_bytes not in PAYLOAD_SIZES:
        raise ValueError("Choose a 16 or 64 KiB JUNK payload")
    original = bridge.wave_format

    def selected(name="wav16"):
        base = original(name)
        return padded_format(base, padding_bytes) if name == "wav24" else base

    with patch.object(bridge, "wave_format", selected):
        yield
