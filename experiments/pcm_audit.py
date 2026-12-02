"""Verify native stereo PCM from the capture converter through successful local HTTP writes."""

import hashlib
import time


class PCMWindows:
    """Hash 240 stereo PCM24 frames at a time, independently of callback/write sizes."""
    frames = 240
    size = frames * 6
    digest_size = 16

    def __init__(self):
        self.hashes = bytearray()
        self.pending = bytearray()
        self.tags = bytearray()
        self.tagged_bytes = self.calls = self.total = 0

    def add(self, data, tagged=False):
        self.calls += 1
        self.total += len(data)
        view = memoryview(data)
        while view:
            count = min(self.size - len(self.pending), len(view))
            self.pending.extend(view[:count])
            if tagged:
                self.tagged_bytes += count
            view = view[count:]
            if len(self.pending) == self.size:
                self.hashes.extend(hashlib.blake2s(self.pending, digest_size=self.digest_size).digest())
                # 2 = fully tagged, 1 = partly tagged, 0 = untagged.
                self.tags.append(2 if self.tagged_bytes == self.size else int(self.tagged_bytes > 0))
                self.pending.clear()
                self.tagged_bytes = 0

    def find(self, wire, require_silent=False):
        """Locate an aligned slice; optionally require genuine native silence for keepalive."""
        if not wire.hashes:
            return None
        tagged = [i for i, tag in enumerate(wire.tags) if tag] if require_silent else []
        start = 0
        while (pos := self.hashes.find(wire.hashes, start)) >= 0:
            window, remainder = divmod(pos, self.digest_size)
            if not remainder and all(self.tags[window + i] == 2 for i in tagged):
                return window * self.frames
            start = pos + 1
        return None


class PCMAudit:
    """Compare converted capture PCM with successful local HTTP payload writes, per GET."""
    def __init__(self, standard_sender):
        self.capture = PCMWindows()
        self.connections = {}
        self.standard_sender = standard_sender

    def captured(self, raw, pcm):
        # A nonzero source can quantise to silence. The standard sender only
        # substitutes keepalive for a genuinely zero native capture block.
        idle = self.standard_sender and pcm == bytes(len(pcm)) and not any(memoryview(raw).cast("f"))
        self.capture.add(pcm, idle)

    def wrote(self, connection, block, written, known_keepalive=False):
        if connection not in self.connections:
            self.connections[connection] = dict(raw=PCMWindows(),
                                                policy=PCMWindows() if self.standard_sender else None,
                                                incomplete=0, idle_bytes=0)
        record = self.connections[connection]
        if type(written) is not int or not 0 <= written <= len(block):
            record["incomplete"] += 1
            return
        if written != len(block):
            record["incomplete"] += 1
        payload = memoryview(block)[:written]
        record["raw"].add(payload)
        if self.standard_sender:
            record["policy"].add(bytes(written) if known_keepalive else payload, known_keepalive)
            if known_keepalive:
                record["idle_bytes"] += written

    def report(self, stats):
        result = dict(scope="converted_capture_to_local_http_write", sample_format="stereo_pcm24le_48000",
                      canonical_window_frames=PCMWindows.frames,
                      capture_chunks=self.capture.calls, live_chunks=0, status="no_live_writes",
                      contiguous_capture_match=None, matches_transport_policy=None)
        sessions = []
        for own, record in sorted(self.connections.items()):
            raw, policy = record["raw"], record["policy"]
            report = dict(generation=own, live_chunks=raw.calls, live_bytes=raw.total,
                          keepalive_bytes=record["idle_bytes"], unverified_tail_bytes=len(raw.pending),
                          incomplete_writes=record["incomplete"], contiguous_capture_match=None,
                          matches_transport_policy=None, status="incomplete_payload")
            if raw.hashes:
                strict_offset = self.capture.find(raw)
                strict = strict_offset is not None
                report.update(complete_window_frames=len(raw.tags) * PCMWindows.frames,
                              complete_windows_match_capture_slice=strict)
                if not raw.pending and not record["incomplete"]:
                    offset = strict_offset
                    policy_ok = strict
                    status = "exact_capture_slice" if strict else "different_payload"
                    if policy is not None and record["idle_bytes"]:
                        if stats.get("underruns") == stats.get("dropped") == 0:
                            offset = self.capture.find(policy, require_silent=True)
                            policy_ok = offset is not None
                            status = "intentional_idle_keepalive" if policy_ok else "different_payload"
                        else:
                            # A queue underrun and deliberate idle substitution emit
                            # the same filler. The write alone cannot identify its cause.
                            offset, policy_ok, status = None, None, "unverified_keepalive_origin"
                    report.update(status=status, contiguous_capture_match=strict,
                                  matches_transport_policy=policy_ok, first_matching_capture_offset_frames=offset)
            sessions.append(report)
        if len(sessions) == 1:
            result.update(sessions[0])
        elif sessions:
            # Warm-up discard may recur on a new GET. Never concatenate two
            # independent live sessions and call the result a continuity failure.
            result.update(status="multiple_live_connections", connections=sessions,
                          live_chunks=sum(s["live_chunks"] for s in sessions))
        return result


class TimedPayloadWriter:
    """Observe the underlying local writer after the experiment's pacing layer."""
    def __init__(self, stream, own, writer, audit, accepted):
        self.stream, self.own, self.writer = stream, own, writer
        self.audit, self.accepted = audit, accepted
        self.idle_blocks = ({id(b) for b in stream.wave.noise} if audit and audit.standard_sender else set())

    def write(self, block):
        # sendall may release the GIL during teardown or a new connection.
        live = self.stream.live and self.stream.generation == self.own
        try:
            written = self.writer.write(block)
        except OSError:
            if live and self.audit is not None:
                # A failed sendall does not reveal the transmitted prefix.
                self.audit.wrote(self.own, block, None)
            raise
        now = time.monotonic_ns() / 1e6
        if live:
            if self.audit is not None:
                self.audit.wrote(self.own, block, written, id(block) in self.idle_blocks)
            if type(written) is int and written == len(block):
                self.accepted(block, now)
        return written
