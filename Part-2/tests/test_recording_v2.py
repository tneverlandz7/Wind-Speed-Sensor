import csv
import io
import sys
from pathlib import Path
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from calibration_recording import WindowRecorder, parse_recording_command
from reference_calibration import read_windows


class RecordingV2Tests(unittest.TestCase):
    def test_terminal_rejects_duplicate_and_disabled_zero_before_saving(self):
        recorder = WindowRecorder(io.StringIO(), enabled={'thin': True, 'thick': False})
        recorder.begin('zero', 'first', 100, 'thin')
        recorder.end(110)
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            recorder.begin('zero', 'second', 111, 'thin')
        with self.assertRaisesRegex(ValueError, 'disabled'):
            recorder.begin('zero', 'thick', 112, 'thick')
        recorder.begin('cal', 'valid', 113, 'both')
        self.assertEqual(len(recorder.rows), 2)

    def test_current_terminal_commands_and_targets(self):
        self.assertEqual(parse_recording_command('beginzero thin rest'), ('zero', 'thin', 'rest'))
        self.assertEqual(parse_recording_command('begincal both low'), ('cal', 'both', 'low'))
        self.assertEqual(parse_recording_command('beginval thick high'), ('val', 'thick', 'high'))
        self.assertEqual(parse_recording_command('end'), ('end', None, None))
        for command in ('begin zero thin rest', 'beginzero both rest', 'begincal other low'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                parse_recording_command(command)

    def test_zero_windows_are_explicit_per_enabled_plate_and_nonzero_can_target_both(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'windows.csv'
            with path.open('w+',newline='') as stream:
                recorder=WindowRecorder(stream)
                recorder.begin('zero','thin_zero',100,'thin');recorder.end(110)
                recorder.begin('zero','thick_zero',111,'thick');recorder.end(121)
                recorder.begin('cal','low_speed',122,'both');recorder.end(132)
                recorder.stop()
            windows=read_windows(path,{'thin':True,'thick':True})
            self.assertEqual([row['target'] for row in windows],['thin','thick','both'])

    def test_each_zero_requires_a_specific_plate_and_window_names_are_unique(self):
        recorder=WindowRecorder(io.StringIO())
        with self.assertRaisesRegex(ValueError,'separately'):
            recorder.begin('zero','rest',100,'both')
        recorder.begin('zero','rest',100,'thin');recorder.end(110)
        with self.assertRaisesRegex(ValueError,'unique'):
            recorder.begin('cal','rest',111,'both')


if __name__=='__main__':unittest.main()
