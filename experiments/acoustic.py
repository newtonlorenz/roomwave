"""Measure capture-to-microphone delay using only a synthetic test player."""
import argparse
import contextlib
import fcntl
import json
import math
from pathlib import Path
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import bridge
import rooms
from pcm_audit import PCMAudit, TimedPayloadWriter

# Uneven spacing distinguishes this sequence from an unrelated periodic noise.
ONSETS = (9, 9.53, 10.74, 11.48, 12.96, 13.87, 14.51, 15.69)
RATE = 48000


def add_sweep(data, start):
    """20 ms timing pilot for capture and socket, 80 ms sweep for the mic."""
    from programme_bed import add_pulse
    add_pulse(data, start, 960)
    for i in range(3840):
        t = i / RATE
        fade = min(1, i / 240, (3839 - i) / 240)
        code = round(8000 * 256 * fade * math.sin(math.tau * (1100*t + 20000*t*t)))
        for ch in (0, 1):
            pos = (start + 960 + i) * 6 + 3 * ch
            bed = int.from_bytes(data[pos:pos+3], "little", signed=True)
            data[pos:pos+3] = (code + bed).to_bytes(3, "little", signed=True)


def make_signal(path, onsets, startup_probe=False, programme=False, marker_channel="both", music=False,
                stronger_music=False, sweep=False):
    # Generate true 24-bit input for every candidate, including the WAV16 control.
    from programme_bed import add_pulse, make_bed
    frames = round((onsets[-1] + 4) * RATE)
    if music:
        from music_probe import make_music
        data = make_music(frames, stronger=stronger_music)
    else:
        data = make_bed(frames) if programme else bytearray(frames * 6)
    tones = [(t, 4800) for t in onsets]
    if startup_probe:
        tones += [(2 + i * .32, 3840) for i in range(15)]
    for start, length in tones:
        if sweep:
            add_sweep(data, round(start * RATE))
        else:
            add_pulse(data, round(start * RATE), length, marker_channel)
    with wave.open(str(path), "wb") as file:
        file.setparams((2, 3, RATE, 0, "NONE", ""))
        file.writeframes(data)


def matched_indices(markers, heard, max_delay_ms):
    # Score distinct, ordered matches. Tight tolerance and irregular gaps reduce
    # false matches. Report counts and individual delays even on incomplete runs.
    best = []
    scatter = float("inf")
    for marker in markers:
        for onset in heard:
            offset = onset - marker
            if not 25 <= offset <= max_delay_ms:
                continue
            cursor = 0
            hits = []
            for index, t in enumerate(markers):
                if cursor < len(heard):
                    i = min(range(cursor, len(heard)), key=lambda j: abs(heard[j] - t - offset))
                    if abs(heard[i] - t - offset) <= 35:
                        hits.append((index, i))
                        cursor = i + 1
            values = [heard[j] - markers[i] for i, j in hits]
            centre = statistics.median(values) if values else 0
            deviation = sum(abs(v - centre) for v in values)
            if (len(hits), -deviation) > (len(best), -scatter):
                best, scatter = hits, deviation
    return best


def downstream_timing(writes, heard):
    """Match the two downstream landmarks independently of the capture detector."""
    pairs = matched_indices(writes, heard, 1200)
    delays = [round(heard[j] - writes[i], 2) for i, j in pairs]
    return dict(matched=len(delays), delays_ms=delays,
                mean_ms=round(statistics.mean(delays), 1) if delays else None)


def capture_marker_samples(raw, marker_channel):
    return memoryview(raw).cast("f")[int(marker_channel == "right")::2]


def wire_tone(block, name, marker_channel="both"):
    """Detect positive excursions on the marker channel (left for a stereo marker)."""
    channel = int(marker_channel == "right")
    if name == "float32":
        return max(memoryview(block).cast("f")[channel::2], default=0) > .003
    width = {"wav16": 2, "aiff16": 2, "wav24": 3, "aiff24": 3, "wav32": 4}[name]
    big = name.startswith("aiff")
    offset = channel * width + (0 if big else width - 2)
    view = memoryview(block)
    return any(int.from_bytes(view[i:i + 2], "big" if big else "little", signed=True) > 98
               for i in range(offset, len(block), 2 * width))


def stages(capture, wire, acoustic, expected=len(ONSETS)):
    if not len(capture) == len(wire) == len(acoustic) == expected:
        return {}
    local = [round(w - c, 2) for c, w in zip(capture, wire)]
    speaker = [round(total - first, 2) for total, first in zip(acoustic, local)]
    if min(local) < 0 or min(speaker) < 0:
        return {}
    return {"capture_to_write_ms": local, "write_to_microphone_ms": speaker}


def startup_landmark(writes, heard, connect_ms, downstream):
    """Match the first live prelude write using that run's steady acoustic delay."""
    if not writes or not downstream:
        return None
    predicted = writes[0] + statistics.median(downstream)
    hits = [h for h in heard if h >= writes[0] and abs(h - predicted) <= 55]
    if len(hits) == 1:
        return round(hits[0] - connect_ms, 1)
    return None


def close_child(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@contextlib.contextmanager
def stop_player_before_tap_release(engine, player, immediate):
    # Capture.close executes inside engine.run, before its room cleanup. Keep
    # the process tap muting this player until the player has actually exited.
    name = "ArrivalCapture" if immediate else "Capture"
    base = getattr(engine, name)
    class GuardedCapture(base):
        def close(self):
            try:
                close_child(player)
            finally:
                super().close()
    with patch.object(engine, name, GuardedCapture):
        yield


def validate_warmup(args):
    if args.microframes:
        from warmup import deadlines
        deadlines(args.warmup, args.trim_ms)


def single_run_evidence(result, *, wire_timing=False, pcm_requested=False, source_requested=False):
    """Check one synthetic run, independently of optional envelope diagnostics."""
    n = result["expected"]
    quality = result["pulse_quality"]
    checks = {
        "legacy_complete": bool(result["complete"]),
        "all_onsets": n > 0 and result["captured"] == result["heard"] == len(result["delays_ms"]) == n,
        "all_pulse_cores_continuous": quality == {"continuous": n, "interrupted": 0, "unverified": 0},
    }
    if wire_timing:
        checks["all_wire_stages"] = (result["wire_markers"] == n and
                                     len(result["stages"].get("write_to_microphone_ms", [])) == n)
    if pcm_requested:
        pcm = result["pcm_integrity"]
        checks["capture_to_write_transport_policy"] = (
            pcm.get("matches_transport_policy") is True and
            pcm.get("status") in ("exact_capture_slice", "intentional_idle_keepalive"))
    if source_requested:
        source = result.get("source_pcm", {})
        checks["generated_file_matches_compared_span"] = (source.get("status") == "exact_compared_span" and
                                                         source.get("compared_frames", 0) > 0)
        checks["all_live_source_frames_compared"] = (source.get("live_frames", 0) > 0 and
                                                     source.get("live_frames") == source.get("compared_frames") and
                                                     source.get("unverified_wire_frames") == 0)
    if "music_probe" in result:
        checks["inter_marker_music"] = result["music_probe"].get("assessment") == "no_deep_dips_detected"
    if result.get("startup_probe"):
        checks["first_pip_matched"] = result.get("first_pip_after_connect_ms") is not None
    if result.get("responsive_av"):
        checks["responsive_av_confirmed"] = any(
            e.get("event") == "responsive_av_socket" and e.get("confirmed") is True for e in result["events"])
    return {"passed": all(checks.values()), "checks": checks}


def envelope_summary(markers, heard, pairs, records, expected):
    """Attach the optional diagnostic to legacy matches without changing acceptance."""
    keys = ("full_span", "short_span", "interior_gap")
    counts = dict.fromkeys((*keys, "unverified"), 0)
    by_marker = {}
    for record in records:
        ts = record.get("monotonic_ns")
        if type(ts) is int:
            stamp = ts / 1e6
            # Duplicate summaries cannot reliably identify one pulse.
            by_marker[stamp] = None if stamp in by_marker else record
    details = []
    for i, j in pairs:
        record = by_marker.get(heard[j]) or {}
        kind = record.get("assessment")
        detail = {"capture_index": i, "assessment": "unverified"}
        if len(markers) > expected:
            detail["reason"] = "extra_capture_markers"
        elif kind in keys:
            start, end = record.get("estimated_onset_ns"), record.get("estimated_end_ns")
            gap = record.get("max_internal_gap_ms")
            if (type(start) is int and type(end) is int and 0 < start < end and
                    type(gap) in (float, int) and math.isfinite(gap) and 0 <= gap <= (end-start)/1e6):
                detail.update(assessment=kind, edge_delay_ms=round(start/1e6 - markers[i], 2),
                              span_ms=round((end-start)/1e6, 2), max_gap_ms=round(gap, 2))
                counts[kind] += 1
            else:
                detail["reason"] = "invalid_report"
        elif kind == "unverified":
            reason = record.get("reason")
            detail["reason"] = reason if reason in (
                "insufficient_coverage", "ambiguous_background", "ambiguous_association",
                "no_sustained_tone") else "unverified"
        else:
            detail["reason"] = "missing_or_duplicate_report"
        details.append(detail)
    counts["unverified"] = expected - sum(counts.values())
    return {"counts": counts, "details": details}


@contextlib.contextmanager
def meter_events(executable, seconds, envelope_enabled, heard, pulses, envelopes, music_windows=None,
                 isolate_markers=False, sweep=False):
    cmd = [executable, str(seconds)]
    if sweep:
        cmd.append("--sweep")
    if envelope_enabled:
        cmd.append("--envelope-audit")
    if music_windows is not None:
        cmd.append("--music-probe")
    if isolate_markers:
        if music_windows is None:
            raise ValueError("Marker isolation requires the synthetic music probe.")
        cmd.append("--isolate-markers")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    reader = None
    try:
        try:
            info = json.loads(proc.stdout.readline())
            ready = info.get("event") == "microphone_ready"
        except (ValueError, AttributeError):
            ready = False
        if sweep and (not ready or info.get("rate") != 48000 or info.get("sweep") is not True):
            raise RuntimeError("Sweep timing requires the updated meter and a 48 kHz microphone.")
        if isolate_markers and (not ready or info.get("rate") != 48000 or info.get("isolated_markers") is not True):
            raise RuntimeError("Marker isolation requires the updated meter and a 48 kHz microphone.")
        if not ready:
            raise RuntimeError("The tone detector needs microphone access.")
        def listen():
            for line in proc.stdout:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict):
                    continue
                kind = record.get("event")
                if kind == "acoustic_tone" and type(record.get("monotonic_ns")) is int:
                    heard.append(record["monotonic_ns"] / 1e6)
                elif kind == "acoustic_pulse" and type(record.get("monotonic_ns")) is int:
                    pulses.append(record)
                elif music_windows is not None and kind == "music_bands":
                    points = record.get("points")
                    if not isinstance(points, list):
                        continue
                    for point in points:
                        if (isinstance(point, list) and len(point) == 4 and type(point[0]) is int and
                                all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in point[1:])):
                            music_windows.append((point[0] / 1e6, point[1:]))
                elif envelope_enabled and kind == "acoustic_envelope":
                    envelopes.append(record)
        reader = threading.Thread(target=listen, daemon=True)
        reader.start()
        yield
    finally:
        close_child(proc)
        if reader is not None:
            reader.join()
        proc.stdout.close()


def measure(args):
    validate_warmup(args)
    target = rooms.resolve(args.room)
    def require_idle():
        target.verify()
        if (target.av("GetMediaInfo").get("CurrentURI") or
                target.av("GetTransportInfo").get("CurrentTransportState") not in {"STOPPED", "NO_MEDIA_PRESENT"}):
            raise RuntimeError("The selected room has a source. Stop it and clear it before measuring.")
    require_idle()
    onsets = tuple(t + 9 * repeat + (args.quiet_gap if repeat or i >= 4 else 0)
                   for repeat in range(args.pulse_sets) for i, t in enumerate(ONSETS))
    trial_seconds = (26 if args.format.startswith("flac") else 18) + args.quiet_gap + 9 * (args.pulse_sets - 1)
    source_has_low_bits = False
    markers, heard, events, wire, pulses, envelopes = [], [], [], [], [], []
    envelope_enabled = getattr(args, "envelope_audit", False)
    marker_channel = getattr(args, "marker_channel", "both")
    music = getattr(args, "music_probe", False)
    stronger_music = getattr(args, "stronger_music", False)
    isolate = getattr(args, "isolate_markers", False)
    sweep = getattr(args, "sweep", False)
    music_windows = [] if music else None
    if music:
        from music_probe import assess, contains_pip
    writes = {}
    pcm_audit = (PCMAudit(standard_sender=not (args.microframes or args.product_profile == "immediate"))
                 if args.wire_timing and args.format == "wav24" and hasattr(bridge, "wave_format") else None)
    start = write_start = None
    def observe(raw):
        nonlocal source_has_low_bits
        now = time.monotonic_ns() / 1e6
        if markers and now - markers[-1] < 250:
            return
        samples = capture_marker_samples(raw, marker_channel)
        present = contains_pip(samples) if music else max(samples) > .003
        if present:
            markers.append(now)
            source_has_low_bits |= any(round(x * 8388608) % 256 for x in samples)
    def event(kind, **fields):
        if kind == "live_ready" and start is not None and write_start is not None:
            now = time.monotonic()
            fields.update(connect_to_live_ms=round((now - start) * 1000, 1),
                          stream_to_live_ms=round((now - write_start) * 1000, 1))
        events.append(dict(event=kind, **fields))
    with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
        path = Path(folder) / "signal.wav"
        make_signal(path, onsets, args.startup_probe, args.programme_bed, marker_channel, music, stronger_music, sweep)
        source_audit = None
        if getattr(args, "source_pcm", False):
            from source_pcm import SourcePCM
            source_audit = SourcePCM(path, onsets, marker_channel, pcm_audit)
            stack.callback(source_audit.close)
        stack.enter_context(meter_events(args.meter, trial_seconds + 8, envelope_enabled, heard, pulses, envelopes,
                                         music_windows, isolate_markers=isolate, sweep=sweep))
        player_start = time.monotonic()
        player = subprocess.Popen(["/usr/bin/afplay", str(path)])
        stack.callback(close_child, player)
        stop = threading.Event()
        if args.microframes:
            import warmup
            stack.enter_context(warmup.install(bridge, args.warmup))
        if args.riff_padding:
            import riff_padding
            stack.enter_context(riff_padding.install(bridge, args.riff_padding))
        if args.microframes:
            import microframes
            stack.enter_context(microframes.install(bridge, 5, reserve_ms=args.frame_reserve_ms))
        if args.dejitter_ms:
            import dejitter
            stack.enter_context(dejitter.install(bridge, lead_ms=args.dejitter_ms))
        if args.live_zero:
            import quiet
            stack.enter_context(quiet.live_zero(bridge))
        if args.quiet:
            import quiet
            stack.enter_context(quiet.install(bridge))
        if args.pacing != "standard":
            import pacing
            stack.enter_context(pacing.install(bridge, args.pacing))
        native24 = args.format == "wav24" and hasattr(bridge, "wave_format")
        if args.format in {"aiff16", "aiff24", "wav32", "float32"}:
            if args.format.startswith("aiff"):
                import aiff_wire as adapter
            else:
                import wide_wave as adapter
            stack.enter_context(adapter.install(bridge, args.format, on_capture=observe))
        elif native24:
            encode = bridge.pcm24
            def measured24(raw):
                observe(raw)
                block = encode(raw)
                if pcm_audit is not None:
                    pcm_audit.captured(raw, block)
                return block
            stack.enter_context(patch.object(bridge, "pcm24", measured24))
        elif args.format in {"wav24", "l24"}:
            import pcm_wire
            stack.enter_context(pcm_wire.install(bridge, args.format, on_capture=observe))
        elif args.format in {"flac-pad", "flac-preroll", "flac-both", "flac-fixed"}:
            import flac_reservoir
            blocks = {"flac-pad": 0, "flac-preroll": 260, "flac-both": 260, "flac-fixed": 4000}[args.format]
            stack.enter_context(flac_reservoir.install(
                bridge, on_capture=observe, padding_bytes=65536 if args.format in {"flac-pad", "flac-both"} else 0,
                verbatim_blocks=blocks))
        elif args.format == "flac24":
            import flac_live
            stack.enter_context(flac_live.install(bridge, on_capture=observe))
        else:
            original = bridge.pcm16
            def measured(raw):
                observe(raw)
                return original(raw)
            stack.enter_context(patch.object(bridge, "pcm16", measured))
        stream_name = "ArrivalStream" if args.product_profile == "immediate" else "Stream"
        base = getattr(bridge, stream_name)
        class MeasuredStream(base):
            def __init__(self, cap, target, stop, trim, cushion):
                super().__init__(cap, target, stop, trim, cushion if args.product_profile else args.cushion_ms // 10)
            def send(self, handler):
                if args.responsive_av:
                    # Darwin sys/socket.h. Applied only to the selected room's GET.
                    option = getattr(socket, "SO_NET_SERVICE_TYPE", 0x1116)
                    requested = getattr(socket, "NET_SERVICE_TYPE_RV", 5)
                    handler.connection.setsockopt(socket.SOL_SOCKET, option, requested)
                    actual = handler.connection.getsockopt(socket.SOL_SOCKET, option)
                    if actual != requested:
                        raise OSError("Socket did not accept responsive audiovisual service")
                    event("responsive_av_socket", confirmed=True)
                return super().send(handler)
            def pace(self, writer, own):
                nonlocal write_start
                write_start = time.monotonic()
                if not args.wire_timing:
                    return super().pace(writer, own)
                def accepted(block, now):
                    writes.setdefault(own, []).append(now)
                    if wire and now - wire[-1] < 250:
                        return
                    if music:
                        width = 3 if args.format == "wav24" else 2
                        channel = int(marker_channel == "right")
                        scale = 1 << (8 * width - 1)
                        samples = [int.from_bytes(block[i:i+width], "little", signed=True) / scale
                                   for i in range(channel * width, len(block), 2 * width)]
                        present = contains_pip(samples)
                    else:
                        present = wire_tone(block, args.format, marker_channel)
                    if present:
                        wire.append(now)
                return super().pace(TimedPayloadWriter(self, own, writer, source_audit or pcm_audit, accepted), own)
        if args.wire_timing:
            # Join in-flight writes before finalising the evidence or restoring
            # the instrumented methods. The product socket timeout still applies.
            class MeasuredServer(bridge.RoomServer):
                daemon_threads = False
            stack.enter_context(patch.object(bridge, "RoomServer", MeasuredServer))
        stack.enter_context(patch.object(bridge, stream_name, MeasuredStream))
        stack.enter_context(patch.object(bridge, "STATE", Path(folder)))
        stack.enter_context(patch.object(bridge, "emit", event))
        # Check for source changes immediately before selecting the trial URL.
        # A manual connection exercises the real format choice. Automatic
        # recovery intentionally reverts to 16-bit and is tested separately.
        original_av = type(target).av
        def guarded_av(instance, action, **values):
            if action == "SetAVTransportURI" and values.get("CurrentURI"):
                require_idle()
            return original_av(instance, action, **values)
        with patch.object(type(target), "av", guarded_av), stop_player_before_tap_release(
                bridge, player, args.product_profile == "immediate"):
            options = SimpleNamespace(room=args.room, tap=args.tap, test_pid=player.pid,
                                      monitor_local=False, profile=args.product_profile or "adaptive", trim_ms=args.trim_ms,
                                      format="wav24" if native24 else "wav16",
                                      seconds=trial_seconds, recover=False)
            start = time.monotonic()
            bridge.run(options, target, stop)
        source_result = source_audit.report() if source_audit is not None else None
    early_write, early_heard = [], []
    if args.startup_probe:
        # A two-second silent interval separates the two generated programmes.
        boundary = (player_start + 7.7) * 1000
        early_write = [t for t in wire if t < boundary]
        early_heard = [t for t in heard if t < boundary]
        markers, wire, heard = ([t for t in times if t >= boundary] for times in (markers, wire, heard))
    pairs = matched_indices(markers, heard, 9000)
    delays = [round(heard[j] - markers[i], 1) for i, j in pairs]
    stage_times = stages(markers, wire, delays, len(onsets))
    # Keep relative event times so a reader can investigate timing outliers and
    # spurious detections without a microphone recording or host timestamps.
    timeline = ({name: [round(value - markers[0], 2) for value in values]
                 for name, values in (("capture_ms", markers), ("write_ms", wire), ("microphone_ms", heard))}
                if markers else {})
    ready = [e for e in events if e["event"] == "live_ready"]
    # Keep each matched detection's identity, including on incomplete runs.
    assessed = {p["monotonic_ns"] / 1e6: p for p in pulses}
    details = []
    for i, j in pairs:
        pulse = assessed.get(heard[j], {"assessment": "unverified"})
        details.append(dict(capture_index=i, **{key: pulse[key] for key in
                            ("assessment", "covered_core_windows", "weak_core_windows",
                             "longest_weak_run_ms", "observed_tone_ms") if key in pulse}))
    checks = [pulse["assessment"] for pulse in details]
    diagnostic = ({"envelope_audit": envelope_summary(markers, heard, pairs, envelopes, len(onsets))}
                  if envelope_enabled else {})
    if music:
        # Relate source-score times to microphone host time only when all
        # independent markers agree in order and there are no extra detections.
        aligned = [heard[j] for _, j in pairs] if len(markers) == len(heard) == len(onsets) else []
        diagnostic["music_probe"] = assess(music_windows, onsets, aligned)
        diagnostic["isolated_markers"] = isolate
        if sweep:
            diagnostic["probe"] = "80 ms sweep with 20 ms pilot"
        diagnostic["music_level"] = "stronger" if stronger_music else "standard"
    if args.wire_timing:
        diagnostic["downstream_timing"] = downstream_timing(wire, heard)
    stats = next((e for e in events if e["event"] == "capture_stats"), {})
    gaps = sorted(b-a for times in writes.values() for a, b in zip(times, times[1:]))
    integrity = pcm_audit.report(stats) if pcm_audit is not None else {}
    if source_result is not None:
        diagnostic["source_pcm"] = source_result
    complete = (len(delays) == len(markers) == len(onsets) and len(ready) == 1
                and (args.product_profile or ready[0]["trim_ms"] == args.trim_ms) and stats.get("sent_blocks", 0) > 0
                and stats.get("underruns") == stats.get("dropped") == 0
                and not any(e["event"] == "reconnecting" for e in events))
    result = dict(format=args.format, product_profile=args.product_profile, marker_channel=marker_channel,
                responsive_av=args.responsive_av, programme_bed=args.programme_bed, dejitter_ms=args.dejitter_ms, pcm_integrity=integrity,
                write_gaps_ms=({name: round(gaps[round(q*(len(gaps)-1))], 2)
                                for name, q in (("p50", .5), ("p99", .99), ("max", 1))} if gaps else {}),
                warmup="product" if args.product_profile else args.warmup,
                riff_padding_bytes=args.riff_padding,
                startup_probe=args.startup_probe,
                first_pip_after_connect_ms=startup_landmark(early_write, early_heard, start * 1000,
                                                            stage_times.get("write_to_microphone_ms", [])),
                pulse_quality=dict(continuous=checks.count("continuous"), interrupted=checks.count("interrupted"),
                                   unverified=len(onsets)-checks.count("continuous")-checks.count("interrupted")),
                pulse_details=details,
                microframes=args.microframes or bool(ready and ready[0].get("step_ms") == 5), wire_markers=len(wire),
                stages=stage_times, timeline=timeline, native_wav24=native24, pacing=args.pacing,
                quiet=args.quiet, live_zero=args.live_zero, quiet_gap_s=args.quiet_gap,
                captured_sub_16bit_detail=source_has_low_bits,
                trim_ms=ready[0]["trim_ms"] if ready else args.trim_ms,
                cushion_ms=ready[0]["cushion_ms"] if ready else (args.frame_reserve_ms if args.microframes else args.cushion_ms),
                expected=len(onsets), captured=len(markers), heard=len(heard),
                delays_ms=delays, matched_onsets=len(delays),
                mean_ms=round(statistics.mean(delays), 1) if len(delays) >= 5 else None,
                median_ms=round(statistics.median(delays), 1) if len(delays) >= 5 else None,
                complete=complete, events=events, **diagnostic)
    result["single_run_evidence"] = single_run_evidence(
        result, wire_timing=args.wire_timing, pcm_requested=pcm_audit is not None,
        source_requested=getattr(args, "source_pcm", False))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--room", required=True, help="Explicitly selected, idle Sonos room ID")
    parser.add_argument("--tap", required=True, type=Path)
    parser.add_argument("--meter", required=True, type=Path)
    parser.add_argument("--envelope-audit", action="store_true",
                        help="Request optional pretrigger tone-edge diagnostics from the meter")
    parser.add_argument("--trim-ms", type=int, default=350, choices=range(0, 501, 5))
    parser.add_argument("--cushion-ms", type=int, default=80, choices=range(20, 121, 10))
    parser.add_argument("--format", default="wav16", choices=("wav16", "wav24", "aiff16", "aiff24", "wav32", "float32", "l24", "flac24", "flac-pad", "flac-preroll", "flac-both", "flac-fixed"))
    parser.add_argument("--pacing", choices=("standard", "ramp", "pull"), default="standard")
    silence = parser.add_mutually_exclusive_group()
    silence.add_argument("--quiet", action="store_true", help="Sparse low-level WAV16 keepalive")
    silence.add_argument("--live-zero", action="store_true", help="Keep startup filler, send zero for live silence")
    parser.add_argument("--quiet-gap", type=int, default=0, choices=range(0, 25),
                        help="Additional silent seconds between the fourth and fifth pulse")
    parser.add_argument("--microframes", action="store_true", help="Send 5 ms native capture chunks immediately")
    parser.add_argument("--warmup", choices=("standard", "short", "paired", "tail", "gradual"), default="standard")
    parser.add_argument("--riff-padding", choices=(0, 16384, 65536), type=int, default=0,
                        help="Size of an experimental JUNK chunk before WAV24 data")
    parser.add_argument("--product-profile", choices=("adaptive", "stable", "fast", "immediate", *bridge.MUSIC_BUFFERS),
                        help="Use the actual app profile, including its initial trim and cushion")
    parser.add_argument("--responsive-av", action="store_true",
                        help="Request Darwin responsive audiovisual service on the selected HTTP socket")
    parser.add_argument("--pulse-sets", choices=range(1, 31), type=int, default=1,
                        help="Repeat the eight-pulse programme every nine seconds")
    parser.add_argument("--marker-channel", choices=("both", "left", "right"), default="both",
                        help="Mix calibration tones into the selected synthetic source channels")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--music-probe", action="store_true", help="Play a rhythmic stereo chord and check for deep acoustic dips between the timing tones")
    parser.add_argument("--sweep", action="store_true",
                        help="Measure timing with a frequency sweep. Within-tone quality remains unverified.")
    parser.add_argument("--isolate-markers", action="store_true",
                        help="Remove the six synthetic backing frequencies from tone detection at 48 kHz")
    parser.add_argument("--stronger-music", action="store_true", help="Raise only the music probe bed by 6.72 dB; keep timing pips and room volume unchanged")
    source.add_argument("--programme-bed", action="store_true", help="Add low-level stereo PCM24 between the tones")
    parser.add_argument("--dejitter-ms", choices=(0, 5, 10), type=int, default=0,
                        help="Clock live writes from sample deadlines with the specified lead")
    parser.add_argument("--frame-reserve-ms", type=int, default=0, choices=(0, 10, 20),
                        help="Pace 5 ms writes with this much live capture in reserve")
    parser.add_argument("--source-pcm", action="store_true", help="Compare the generated programme against live HTTP PCM24")
    parser.add_argument("--wire-timing", action="store_true", help="Timestamp synthetic pulse writes on the HTTP connection")
    parser.add_argument("--startup-probe", action="store_true",
                        help="Play short lead-in pips to measure time from connection request to first audible pip")
    options = parser.parse_args()
    if options.product_profile in bridge.MUSIC_BUFFERS and options.format != "wav24":
        parser.error("Adaptive music needs --format wav24")
    if options.sweep and (not options.music_probe or not options.wire_timing or options.startup_probe
                          or options.marker_channel != "both" or options.envelope_audit or options.isolate_markers):
        parser.error("--sweep needs --music-probe --wire-timing and both channels without other tone diagnostics")
    if options.isolate_markers and not options.music_probe:
        parser.error("--isolate-markers requires --music-probe")
    if options.stronger_music and not options.music_probe:
        parser.error("--stronger-music requires --music-probe")
    if options.music_probe and options.format not in {"wav16", "wav24"}:
        parser.error("--music-probe supports native WAV16 and WAV24")
    if options.responsive_av and sys.platform != "darwin":
        parser.error("--responsive-av requires macOS")
    if options.source_pcm and not (options.wire_timing and options.programme_bed and options.format == "wav24"
                                   and hasattr(bridge, "wave_format")
                                   and (options.microframes or options.product_profile == "immediate")):
        parser.error("--source-pcm requires native WAV24, --wire-timing, --programme-bed and a 5 ms sender")
    if options.startup_probe and not options.wire_timing:
        parser.error("--startup-probe requires --wire-timing")
    if options.warmup != "standard" and (not options.microframes or options.frame_reserve_ms):
        parser.error("--warmup requires the zero-reserve 5 ms sender")
    if options.riff_padding and (options.format != "wav24" or not options.microframes):
        parser.error("--riff-padding requires --format wav24 --microframes")
    if options.product_profile and (options.format not in {"wav16", "wav24"} or options.microframes
                                    or options.quiet or options.live_zero or options.pacing != "standard"):
        parser.error("--product-profile requires the original app transport")
    if options.dejitter_ms and (not options.microframes or options.frame_reserve_ms):
        parser.error("--dejitter-ms requires --microframes without a frame reserve")
    if 18 + options.quiet_gap + 9 * (options.pulse_sets - 1) + (8 if options.format.startswith("flac") else 0) > 292:
        parser.error("Pulse sequence exceeds the detector's 300-second observation limit")
    if options.frame_reserve_ms and not options.microframes:
        parser.error("--frame-reserve-ms requires --microframes")
    if options.microframes and (options.format not in {"wav16", "wav24"} or options.pacing != "standard" or options.live_zero or options.quiet):
        parser.error("--microframes requires unmodified WAV16 or WAV24")
    if options.wire_timing and (options.format not in {"wav16", "wav24", "wav32", "float32", "aiff16", "aiff24"}):
        parser.error("--wire-timing requires an uncompressed PCM candidate")
    if options.live_zero and (options.format not in {"wav16", "wav24"} or options.pacing != "standard"):
        parser.error("--live-zero requires standard WAV pacing")
    if options.pacing != "standard" and options.format != "wav16":
        parser.error("Alternate pacing modes are tested only with WAV16")
    if options.quiet and options.format != "wav16":
        parser.error("--quiet is a WAV16 experiment")
    try:
        validate_warmup(options)
    except ValueError as exc:
        parser.error(str(exc))
    def interrupt(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    bridge.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (bridge.STATE / "bridge.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(2, "Disconnect the running Roomwave session before testing.\n")
        print(json.dumps(measure(options)), flush=True)
