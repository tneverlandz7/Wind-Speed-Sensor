import csv
import io
import sys
from pathlib import Path
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from wind.calibration_recording import WindowRecorder, parse_recording_command
from wind.window_analysis import read_windows


class RecordingV2Tests(unittest.TestCase):
    def test_terminal_rejects_duplicate_and_invalid_target_before_saving(self):
        recorder = WindowRecorder(io.StringIO())
        recorder.begin('zero', 'first', 100, 'thick')
        recorder.end(110)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            recorder.begin('zero', 'second', 111, 'thick')
        with self.assertRaisesRegex(ValueError, 'target thick'):
            recorder.begin('zero', 'retired', 112, 'thin')
        recorder.begin('cal', 'valid', 113, 'thick')
        self.assertEqual(len(recorder.rows), 2)

    def test_current_terminal_commands_and_targets(self):
        self.assertEqual(parse_recording_command('beginzero thick rest'), ('zero', 'thick', 'rest'))
        self.assertEqual(parse_recording_command('begincal thick low'), ('cal', 'thick', 'low'))
        self.assertEqual(parse_recording_command('beginval thick high'), ('val', 'thick', 'high'))
        self.assertEqual(parse_recording_command('end'), ('end', None, None))
        for command in ('begin zero thin rest', 'beginzero both rest', 'begincal other low'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                parse_recording_command(command)

    def test_each_zero_requires_a_specific_plate_and_window_names_are_unique(self):
        recorder=WindowRecorder(io.StringIO())
        with self.assertRaisesRegex(ValueError,'target thick'):
            recorder.begin('zero','rest',100,'both')
        recorder.begin('zero','rest',100,'thick');recorder.end(110)
        with self.assertRaisesRegex(ValueError,'unique'):
            recorder.begin('cal','rest',111,'thick')


if __name__=='__main__':unittest.main()
