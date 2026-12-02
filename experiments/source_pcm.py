"""Frame-align generated stereo PCM24 to successful local HTTP writes, without saving wire PCM."""

import hashlib
import mmap
import struct
import wave
from dataclasses import dataclass, field

RATE = 48000
FRAME = 6
SIGN = bytes(int(x >= 128) for x in range(256))
LANDMARK = 96


def channel_digest(block, ch):
    # All three bytes of every sample, grouped by byte plane. No rounding,
    # gain correction or truncation to the top 16 bits.
    start = ch * 3
    return hashlib.blake2s(block[start::6] + block[start + 1::6] + block[start + 2::6],
                           digest_size=16).digest()


def occurrences(haystack, needle):
    start = 0
    while (pos := haystack.find(needle, start)) >= 0:
        yield pos
        start = pos + 1


def data_chunk(file):
    file.seek(12)  # wave.open below has already validated the container.
    while header := file.read(8):
        if len(header) != 8:
            break
        name, size = struct.unpack('<4sI', header)
        if name == b'data':
            return file.tell(), size
        file.seek(size + (size & 1), 1)
    raise ValueError('Missing WAV data chunk')


def shape(block):
    """Amplitude ordering in each channel, independent of marker-sign detection and positive gain."""
    frames = len(block) // FRAME
    if frames < 32:
        return None
    indices = [FRAME * (i * frames // 32) for i in range(32)]
    channels = []
    for ch in (0, 1):
        values = [int.from_bytes(block[at + 3*ch:at + 3*ch + 3], 'little', signed=True)
                  for at in indices]
        if max(values) == min(values):
            return None
        # Compare pairs spread throughout the write, separately on left and right.
        channels.append(sum(int(x > values[(i + 11) % 32]) << i for i, x in enumerate(values)))
    return tuple(channels)


@dataclass
class Session:
    windows: list = field(default_factory=list)
    tails: dict = field(default_factory=dict)
    landmark_votes: dict = field(default_factory=dict)
    fade_votes: dict = field(default_factory=dict)
    frames: int = 0
    incomplete: int = 0

class SourcePCM:
    """Compare each GET independently. Retain digests and bounded sign context only."""

    def __init__(self, path, onsets, marker_channel, transport_audit):
        self.transport = transport_audit
        self.standard_sender = False
        self.sessions = {}
        with wave.open(str(path), 'rb') as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (2, 3, RATE, 'NONE'):
                raise ValueError('Source audit requires generated stereo 48 kHz PCM24')
            self.source_frames = wav.getnframes()
        with path.open('rb') as file:
            self.data_start, size = data_chunk(file)
            if size != self.source_frames * FRAME:
                raise ValueError('Source has incomplete PCM24 frames')
            self.reference = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
        self.landmarks = {}
        try:
            if self.data_start + size > len(self.reference):
                raise ValueError('Truncated WAV data')
            self.onsets = [round(t * RATE) for t in onsets]
            # Seven non-overlapping stereo PCM signatures in the unique 5 ms fade.
            # Only preserve signatures that the complete known source contains once.
            self.fade = {}
            for shift in range(24, 217, 32):
                source_frame = 5 * RATE + shift
                pos = self.data_start + FRAME * source_frame
                needle = self.reference[pos:pos + FRAME * 16]
                if (len(needle) == FRAME * 16 and any(needle[0::6]) and any(needle[3::6])
                        and self.reference.find(needle, self.data_start, pos) < 0
                        and self.reference.find(needle, pos+1, self.data_start + size) < 0):
                    self.fade[needle] = source_frame
            channels = {'left': (0,), 'right': (1,), 'both': (0, 1)}[marker_channel]
            # Pulse-set repetitions can share identical landmarks. Search the
            # *entire* reference for each pattern and retain every possible offset.
            # Ignore patterns with many hits (e.g. silence or periodic bed alone).
            for ch in channels:
                signs = self.reference[self.data_start + 3 * ch + 2:self.data_start + size:6].translate(SIGN)
                patterns = {}
                for start in onsets[:8]:
                    for edge in (round(start * RATE), round(start * RATE) + 4800):
                        at = edge - LANDMARK // 2
                        if at < 0 or at + LANDMARK > len(signs):
                            continue
                        pattern = signs[at:at + LANDMARK]
                        if pattern in patterns or pattern.count(1) < 3 or pattern.count(0) < 3:
                            continue
                        positions = []
                        for pos in occurrences(signs, pattern):
                            positions.append(pos)
                            if len(positions) > 64:
                                break
                        if len(positions) <= 64:
                            patterns[pattern] = positions
                self.landmarks[ch] = patterns
        except BaseException:
            self.close()
            raise

    def close(self):
        self.reference.close()

    def wrote(self, own, block, written, known_keepalive=False):
        if self.transport is not None:
            self.transport.wrote(own, block, written, known_keepalive)
        if own not in self.sessions:
            self.sessions[own] = Session()
        session = self.sessions[own]
        if type(written) is not int or written != len(block) or not written or written % FRAME:
            session.incomplete += 1
            return
        if session.incomplete:
            return  # The missing prefix length may be unknowable after a failed sendall.
        block = bytes(block)  # Typically already bytes; also accept a transient buffer view.
        count = written // FRAME
        # Save a scale-independent secondary fingerprint every 25 ms. Each
        # write always keeps both full-depth digests, including low bits.
        feature = shape(block) if len(session.windows) % 5 == 0 else None
        session.windows.append((count, channel_digest(block, 0), channel_digest(block, 1), feature))
        for pattern, source_frame in self.fade.items():
            pos = block.find(pattern)
            if pos >= 0 and pos % FRAME == 0:
                offset = source_frame - (session.frames + pos // FRAME)
                session.fade_votes.setdefault(offset, set()).add(source_frame)
        for ch, patterns in self.landmarks.items():
            previous = session.tails.get(ch, b'')
            signs = previous + block[3 * ch + 2::6].translate(SIGN)
            for pattern, indices in patterns.items():
                for local in occurrences(signs, pattern):
                    wire_pos = session.frames - len(previous) + local
                    # A coincidental sign match must not veto an otherwise
                    # well-established offset. Count each wire landmark only once.
                    votes = session.landmark_votes.setdefault(wire_pos, set())
                    votes.update(pos - wire_pos for pos in indices)
            session.tails[ch] = signs[-(LANDMARK - 1):]
        session.frames += count

    def validate(self, session, offset):
        """Check candidate offsets against independent, non-silent stereo writes."""
        frame = offset
        matched = exact = checked = near_marker = 0
        first = last = None
        # Work after playback. Each candidate gets the same wire windows.
        for count, left, right, observed_shape in session.windows:
            if observed_shape is not None and 0 <= frame and frame + count <= self.source_frames:
                begin = self.data_start + FRAME * frame
                reference = self.reference[begin:begin + FRAME * count]
                expected_shape = shape(reference)
                checked += 1
                if expected_shape is not None:
                    identical = channel_digest(reference, 0) == left and channel_digest(reference, 1) == right
                    similar = all(bin(a ^ b).count('1') <= 2 for a, b in zip(expected_shape, observed_shape))
                    if identical or similar:
                        matched += 1
                        exact += int(identical)
                        first = frame if first is None else first
                        last = frame
                        if any(start <= frame < start + 4800 for start in self.onsets):
                            near_marker += 1
            frame += count
        span = 0 if first is None else last - first
        return dict(checked_windows=checked, shape_or_exact_windows=matched, exact_stereo_windows=exact,
                    corroborated_marker_windows=near_marker, corroborated_span_frames=span)

    def session_report(self, own, session):
        votes = {}
        for position, candidates in session.landmark_votes.items():
            for offset in candidates:
                votes.setdefault(offset, set()).add(position)
        result = dict(generation=own, status='unverified_alignment', live_frames=session.frames,
                      marker_landmarks=len(session.landmark_votes), possible_offsets=len(votes),
                      max_landmark_votes=max((len(v) for v in votes.values()), default=0),
                      max_unique_fade_windows=max((len(v) for v in session.fade_votes.values()), default=0),
                      incomplete_writes=session.incomplete)
        if session.incomplete:
            result['status'] = 'incomplete_write'
            return result
        eligible = set(k for k, v in votes.items() if len(v) >= 2)
        eligible.update(k for k, v in session.fade_votes.items() if len(v) >= 2)
        order = sorted(eligible, key=lambda k: (len(session.fade_votes.get(k, ())), len(votes.get(k, ()))), reverse=True)
        if not order:
            result['alignment_reason'] = 'insufficient_landmark_support'
            return result
        # Bound independent reference scans. A skipped offset remains a rival
        # at its full support, even though its waveform has not been validated.
        omitted = order[24:]
        scored = []
        best_stereo = 0
        order = order[:24]
        for offset in order:
            validation = self.validate(session, offset)
            best_stereo = max(best_stereo, validation['shape_or_exact_windows'])
            valid = (validation['shape_or_exact_windows'] >= 4
                     and validation['corroborated_marker_windows'] >= 1
                     and validation['corroborated_span_frames'] >= RATE // 10)
            fraction = validation['shape_or_exact_windows'] / max(1, validation['checked_windows'])
            fade = len(session.fade_votes.get(offset, ()))
            # The unique fade can establish the original location even when a
            # later sample slip invalidates the remainder. Without it, demand
            # consistent independent evidence across most of the checked span.
            if valid and (fade >= 2 or fraction >= .8):
                scored.append((offset, fade, len(votes.get(offset, ())), validation))
        result['corroborated_offsets'] = len(scored)
        result['best_independent_stereo_windows'] = best_stereo
        if not scored:
            result['alignment_reason'] = 'insufficient_independent_stereo_evidence'
            return result
        scored.sort(key=lambda t: (t[1], t[2]), reverse=True)
        offset, fade, support, validation = scored[0]
        if omitted:
            rival = omitted[0]
            if session.fade_votes.get(rival) or (not fade and support - len(votes.get(rival, ())) < 2):
                result['alignment_reason'] = 'unvalidated_competing_offsets'
                return result
        if len(scored) > 1:
            rival = scored[1]
            # A unique fade trumps repeat aliases. Otherwise require two
            # additional independent wire landmarks to distinguish a runner-up.
            if (fade and rival[1]) or (not fade and support - rival[2] < 2):
                result['alignment_reason'] = 'corroborated_offsets_tied'
                return result
        result.update(alignment_evidence=validation, supporting_landmarks=support, unique_fade_windows=fade)
        conflicts = [p for p, values in session.landmark_votes.items() if offset not in values]
        result['conflicting_landmarks'] = len(conflicts)
        result['first_conflicting_landmark_wire_frame'] = min(conflicts, default=None)
        frame = offset
        start = end = None
        first_difference = None
        differences = [0, 0]
        detail_windows = [0, 0]
        compared = exact_frames = unequal = 0
        for count, left, right, _ in session.windows:
            if 0 <= frame and frame + count <= self.source_frames:
                begin = self.data_start + FRAME * frame
                reference = self.reference[begin:begin + FRAME * count]
                if start is None:
                    start = frame
                end = frame + count
                compared += 1
                match = True
                for ch, actual in enumerate((left, right)):
                    if any(reference[3 * ch::6]):
                        detail_windows[ch] += 1
                    if channel_digest(reference, ch) != actual:
                        match = False
                        differences[ch] += 1
                if match:
                    exact_frames += count
                else:
                    unequal += 1
                    if first_difference is None:
                        first_difference = [frame, frame + count]
            frame += count
        if not compared:
            return result
        span = end - start
        result.update(status='different_pcm' if unequal else 'exact_compared_span',
                      wire_frame_zero_source_offset=offset, source_span_frames=[start, end],
                      compared_frames=span, frames_in_exact_windows=exact_frames,
                      unverified_wire_frames=session.frames - span, compared_windows=compared,
                      unequal_windows=unequal, unequal_windows_left_right=differences,
                      first_unequal_source_window=first_difference,
                      source_windows_with_low_byte_detail_left_right=detail_windows)
        return result

    def report(self):
        reports = [self.session_report(k, v) for k, v in sorted(self.sessions.items())]
        result = dict(scope='generated_source_to_successful_local_http_write',
                      sample_format='stereo_pcm24le_48000', source_frames=self.source_frames,
                      alignment='voted_landmarks_with_independent_stereo_validation', window='one_successful_live_write',
                      span_end='exclusive')
        if len(reports) == 1:
            result.update(reports[0])
        else:
            result.update(status='multiple_live_connections' if reports else 'no_live_writes', connections=reports)
        return result
