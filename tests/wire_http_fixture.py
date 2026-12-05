"""Loopback HTTP fixture with explicit session lifetime and joined handlers."""
from contextlib import contextmanager
import sys
import threading
from types import SimpleNamespace


@contextmanager
def wire_server(bridge, stream, wake=lambda: None):
    errors = []

    class Server(bridge.RoomServer):
        daemon_threads = False  # server_close waits for every request handler

        def handle_error(self, request, client_address):
            errors.append(sys.exc_info()[1])

    # The wire tests omit the topology supervisor that renews this lease every
    # 300 ms in production. Control the fixture's lifetime explicitly instead
    # of tying protocol assertions to the real 1.5 s lease. test_transport
    # exercises the real route, source, expiration and cancellation checks.
    lease = threading.Event()
    stream.lease = SimpleNamespace(valid=lease.is_set)
    with Server(("127.0.0.1", 0), bridge.handler_for(stream)) as server:
        server.room_ip = "127.0.0.1"
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        lease.set()
        try:
            yield server
        finally:
            lease.clear()
            stream.stop.set()
            wake()
            server.shutdown()
            thread.join(1)
    if errors:
        raise AssertionError("Loopback HTTP handler failed") from errors[0]
