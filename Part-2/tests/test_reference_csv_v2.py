import csv
import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from reference_calibration import AnalysisSettings, read_windows, select_calibration_plate


class VersionTwoCalibrationTests(unittest.TestCase):
    def test_analysis_settings_cannot_relax_minimum_trim_or_usable_duration(self):
        for settings in ({'trim_s': 0}, {'min_duration_s': 3.2}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                AnalysisSettings(**settings)

    def test_windows_require_explicit_plate_target(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'windows.csv'
            with path.open('w',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=['name','role','target','start_epoch','end_epoch'])
                writer.writeheader()
                writer.writerows([
                    {'name':'zero','role':'zero','target':'thick','start_epoch':1,'end_epoch':11},
                    {'name':'low','role':'cal','target':'thick','start_epoch':23,'end_epoch':33},
                    {'name':'high','role':'val','target':'thick','start_epoch':34,'end_epoch':44},])
            windows=read_windows(path)
            self.assertEqual([row['target'] for row in windows],['thick'] * 3)

if __name__=='__main__':unittest.main()
