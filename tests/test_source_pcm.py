"""Generated-file comparisons use synthetic writes only; no audio I/O."""

from pathlib import Path
import tempfile
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'experiments'))
import acoustic
from source_pcm import SourcePCM, RATE
import wave


class GeneratedSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.temp.name) / 'fixture.wav'
        cls.markers = (6.13, 6.79, 7.42)
        acoustic.make_signal(cls.path, cls.markers, programme=True)
        with wave.open(str(cls.path), 'rb') as file:
            cls.pcm = file.readframes(file.getnframes())

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def audit(self):
        audit = SourcePCM(self.path, self.markers, 'both', None)
        self.addCleanup(audit.close)
        return audit

    @staticmethod
    def send(audit, data, own=1):
        for i in range(0, len(data), 1440):
            block = data[i:i+1440]
            audit.wrote(own, block, len(block))

    def test_exact_uneven_offset_and_nonoverlapping_tail(self):
        audit = self.audit()
        offset = 5 * RATE + 137
        self.send(audit, self.pcm[offset*6:] + bytes(480*6))
        row = audit.report()
        self.assertEqual(row['status'], 'exact_compared_span')
        self.assertEqual(row['wire_frame_zero_source_offset'], offset)
        self.assertEqual(row['source_span_frames'][0], offset)
        self.assertEqual(row['compared_frames'], row['frames_in_exact_windows'])
        self.assertGreaterEqual(row['unverified_wire_frames'], 480)
        self.assertGreater(min(row['source_windows_with_low_byte_detail_left_right']), 100)

    def test_preceding_and_trailing_silence(self):
        audit = self.audit()
        self.send(audit, bytes(313*6) + self.pcm + bytes(123*6))
        row = audit.report()
        self.assertEqual(row['status'], 'exact_compared_span')
        self.assertEqual(row['wire_frame_zero_source_offset'], -313)
        self.assertGreaterEqual(row['unverified_wire_frames'], 436)

    def test_reports_low_bit_changes_and_nonunity_gain(self):
        offset = 5 * RATE + 17
        data = bytearray(self.pcm[offset*6:8*RATE*6])
        for i in range(0, len(data), 6):
            right = int.from_bytes(data[i+3:i+6], 'little', signed=True)
            data[i+3:i+6] = (right//2).to_bytes(3, 'little', signed=True)
        data[240*6] ^= 1
        audit = self.audit()
        self.send(audit, data)
        row = audit.report()
        self.assertEqual(row['status'], 'different_pcm')
        self.assertEqual(row['wire_frame_zero_source_offset'], offset)
        self.assertEqual(row['unequal_windows_left_right'], [1, row['compared_windows']])
        audit = self.audit()
        attenuated = bytearray(self.pcm[offset*6:8*RATE*6])
        for i in range(0, len(attenuated), 3):
            sample = int.from_bytes(attenuated[i:i+3], 'little', signed=True)
            attenuated[i:i+3] = (sample // 2).to_bytes(3, 'little', signed=True)
        self.send(audit, attenuated)
        row = audit.report()
        self.assertEqual(row['status'], 'different_pcm')
        self.assertEqual(row['wire_frame_zero_source_offset'], offset)

    def test_discontinuity_keeps_first_confirmed_alignment(self):
        audit = self.audit()
        offset = 5 * RATE + 41
        middle = round(6.6 * RATE)
        self.send(audit, self.pcm[offset*6:middle*6] + self.pcm[(middle+3)*6:8*RATE*6])
        row = audit.report()
        self.assertEqual(row['status'], 'different_pcm')
        self.assertEqual(row['wire_frame_zero_source_offset'], offset)
        self.assertIsNotNone(row['first_conflicting_landmark_wire_frame'])
        start, end = row['first_unequal_source_window']
        self.assertLessEqual(start, middle)
        self.assertGreater(end, middle)

    def test_repeated_markers_do_not_establish_a_unique_offset(self):
        path = Path(self.temp.name) / 'repeat.wav'
        times = self.markers + tuple(t+9 for t in self.markers)
        acoustic.make_signal(path, times, programme=True, marker_channel='right')
        audit = SourcePCM(path, times, 'right', None)
        self.addCleanup(audit.close)
        with wave.open(str(path), 'rb') as file:
            file.setpos(6*RATE + 37)
            self.send(audit, file.readframes(round(.95*RATE)))
        row = audit.report()
        self.assertEqual(row['status'], 'unverified_alignment')
        self.assertGreaterEqual(row['marker_landmarks'], 2)
        self.assertGreaterEqual(row['possible_offsets'], 2)

    def test_spurious_landmark_does_not_veto_real_evidence_without_fade(self):
        # Copying a marker edge to an unrelated position used to intersect the
        # candidates down to an empty set despite exact audio everywhere else.
        offset = 5 * RATE + 4000
        data = bytearray(self.pcm[offset*6:8*RATE*6])
        actual = round(self.markers[0] * RATE) - 48
        planted = 18000
        data[planted*6:(planted+96)*6] = self.pcm[actual*6:(actual+96)*6]
        audit = self.audit()
        self.send(audit, data)
        row = audit.report()
        self.assertEqual(row['status'], 'different_pcm')
        self.assertEqual(row['wire_frame_zero_source_offset'], offset)
        self.assertGreaterEqual(row['conflicting_landmarks'], 1)
        self.assertEqual(row['unique_fade_windows'], 0)
        self.assertGreater(row['alignment_evidence']['exact_stereo_windows'], 20)

    def test_sign_only_impostor_needs_independent_stereo_evidence(self):
        import random
        rng = random.Random(4901)
        offset = 5 * RATE + 900
        data = bytearray(self.pcm[offset*6:8*RATE*6])
        for i in range(0, len(data), 3):
            original = int.from_bytes(data[i:i+3], 'little', signed=True)
            forged = rng.randrange(1, 20000) * (-1 if original < 0 else 1)
            data[i:i+3] = forged.to_bytes(3, 'little', signed=True)
        audit = self.audit()
        self.send(audit, data)
        row = audit.report()
        self.assertGreaterEqual(row['max_landmark_votes'], 4)
        self.assertEqual(row['status'], 'unverified_alignment')
        self.assertEqual(row['alignment_reason'], 'insufficient_independent_stereo_evidence')

    def test_full_repeating_programme_fade_disambiguates_octet_aliases(self):
        path = Path(self.temp.name) / 'long.wav'
        times = tuple(t + 9 * repeat for repeat in range(8) for t in acoustic.ONSETS)
        acoustic.make_signal(path, times, programme=True, marker_channel='right')
        audit = SourcePCM(path, times, 'right', None)
        self.addCleanup(audit.close)
        offset = 4*RATE + 37
        with wave.open(str(path), 'rb') as file:
            file.setpos(offset)
            while block := file.readframes(240):
                audit.wrote(1, block, len(block))
        row = audit.report()
        self.assertEqual(row['status'], 'exact_compared_span')
        self.assertEqual(row['wire_frame_zero_source_offset'], offset)
        self.assertGreaterEqual(row['unique_fade_windows'], 2)
        self.assertGreater(row['supporting_landmarks'], 60)
        self.assertGreaterEqual(row['corroborated_offsets'], 2)
        self.assertEqual(row['frames_in_exact_windows'], row['compared_frames'])

    def test_silence_partial_writes_and_separate_connections(self):
        audit = self.audit()
        self.send(audit, bytes(1440 * 20))
        self.assertEqual(audit.report()['status'], 'unverified_alignment')
        audit.wrote(2, bytes(1440), None)
        row = audit.report()
        self.assertEqual(row['status'], 'multiple_live_connections')
        self.assertEqual(row['connections'][1]['status'], 'incomplete_write')


if __name__ == '__main__':
    unittest.main()
