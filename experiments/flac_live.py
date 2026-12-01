"""Experimental native 48 kHz/24-bit FLAC transport for the acoustic harness.

Only active inside install() in an isolated test process. Requires libFLAC
from the machine running the experiment. No dependency is added to Roomwave.
"""

import array
import contextlib
import ctypes as C
import ctypes.util
import math
from pathlib import Path
import subprocess
from unittest.mock import patch


def pcm24(raw):
    """Signed 24-bit values in the int32 containers libFLAC accepts."""
    def sample(x):
        if math.isnan(x):
            return 0
        if x >= 1:
            return 8388607
        if x <= -1:
            return -8388608
        return min(8388607, round(x * 8388608))

    return array.array("i", map(sample, array.array("f", raw))).tobytes()


WriteCallback = C.CFUNCTYPE(C.c_int, C.c_void_p, C.c_void_p, C.c_size_t,
                            C.c_uint32, C.c_uint32, C.c_void_p)


class EncoderLibrary:
    def __init__(self):
        path = ctypes.util.find_library("FLAC")
        if not path:
            prefix = subprocess.check_output(["brew", "--prefix", "flac"], text=True).strip()
            path = str(Path(prefix) / "lib/libFLAC.dylib")
        self.lib = C.CDLL(path)
        void = C.c_void_p
        uint = C.c_uint32
        self.new = self.bind("new", void)
        self.delete = self.bind("delete", None, void)
        self.init = self.bind("init_stream", C.c_int, void, WriteCallback, void, void, void, void)
        self.encode = self.bind("process_interleaved", C.c_int, void, C.POINTER(C.c_int32), uint)
        self.finish = self.bind("finish", C.c_int, void)

    def bind(self, name, returns, *args):
        method = getattr(self.lib, "FLAC__stream_encoder_" + name)
        method.argtypes = args
        method.restype = returns
        return method


@contextlib.contextmanager
def encoder(library, output, permitted, frames):
    """Feed little-endian interleaved int32 containers, one 10 ms block/call."""
    instance = library.new()
    if not instance:
        raise MemoryError("Could not allocate FLAC encoder")
    error = None

    @WriteCallback
    def send(_, address, count, samples, number, context):
        nonlocal error
        try:
            if not permitted():
                raise OSError("FLAC stream lease ended")
            output.write(C.string_at(address, count))
            return 0
        except BaseException as exc:
            # A Python exception must never unwind through a ctypes callback.
            error = exc
            return 1

    class Writer:
        def write(self, block):
            if len(block) != frames * 2 * 4:
                raise ValueError("Unexpected FLAC input size")
            data = (C.c_int32 * (frames * 2)).from_buffer_copy(block)
            if not library.encode(instance, data, frames):
                raise OSError("FLAC stream interrupted") from error

    try:
        # Set the level before setting blocksize since the preset writes both.
        for setting, value in (("compression_level", 0), ("channels", 2),
                               ("sample_rate", 48000), ("bits_per_sample", 24),
                               ("blocksize", frames)):
            setter = library.bind("set_" + setting, C.c_int, C.c_void_p, C.c_uint32)
            if not setter(instance, value):
                raise RuntimeError("Unsupported FLAC setting: " + setting)
        if library.init(instance, send, None, None, None, None) != 0:
            raise OSError("Could not initialise FLAC stream") from error
        yield Writer()
        # A disconnect or expired lease can leave the encoder holding a frame.
        # Only send that last frame if this session still owns the transport.
        if permitted() and not library.finish(instance):
            raise OSError("Could not finish FLAC stream") from error
    finally:
        library.delete(instance)


@contextlib.contextmanager
def install(bridge, on_capture=None):
    """Use inside a dedicated trial process, enclosing bridge.run() and cleanup."""
    library = EncoderLibrary()
    original_metadata = bridge.metadata
    original_handler = bridge.handler_for

    def convert(raw):
        if on_capture:
            on_capture(raw)
        return pcm24(raw)

    class FlacStream(bridge.Stream):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.route = self.route.rsplit(".", 1)[0] + ".flac"

        def pace(self, writer, own):
            def permitted():
                return own == self.generation and self.lease.valid() and not self.stop.is_set()
            with encoder(library, writer, permitted, bridge.FRAMES) as sink:
                super().pace(sink, own)

    def handler(stream):
        class Handler(original_handler(stream)):
            def headers_for_wave(self, head):
                self.send_response(200)
                self.send_header("Content-Type", "audio/flac")
                self.send_header("Connection", "close")
                self.send_header("Accept-Ranges", "none")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
        return Handler

    def metadata(url):
        return original_metadata(url).replace(
            'http-get:*:audio/wav:DLNA.ORG_PN=WAV;DLNA.ORG_OP=01;DLNA.ORG_CI=0;'
            'DLNA.ORG_FLAGS=03700000000000000000000000000000', 'http-get:*:audio/flac:*')

    noise = [array.array("i", (n * 256 for n in array.array("h", block))).tobytes()
             for block in bridge.NOISE]
    with patch.multiple(bridge, Stream=FlacStream, handler_for=handler, metadata=metadata,
                        pcm16=convert, SILENCE=bytes(bridge.FRAMES * 2 * 4), NOISE=noise,
                        HEADER=b""):
        yield
