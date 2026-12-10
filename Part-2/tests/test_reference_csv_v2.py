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
                    {'name':'zero-thin','role':'zero','target':'thin','start_epoch':1,'end_epoch':11},
                    {'name':'zero-thick','role':'zero','target':'thick','start_epoch':12,'end_epoch':22},
                    {'name':'low','role':'cal','target':'both','start_epoch':23,'end_epoch':33},
                    {'name':'high','role':'val','target':'both','start_epoch':34,'end_epoch':44},])
            windows=read_windows(path)
            self.assertEqual([row['target'] for row in windows],['thin','thick','both','both'])

    def test_two_zero_windows_may_precede_calibration(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'windows.csv'
            with path.open('w',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=['name','role','target','start_epoch','end_epoch'])
                writer.writeheader()
                writer.writerows([
                    {'name':'zt','role':'zero','target':'thin','start_epoch':1,'end_epoch':11},
                    {'name':'zb','role':'zero','target':'thick','start_epoch':12,'end_epoch':22},
                    {'name':'low','role':'cal','target':'both','start_epoch':23,'end_epoch':33},])
            self.assertEqual(len(read_windows(path)),3)

    def test_thick_zero_can_follow_a_thin_window(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'windows.csv'
            path.write_text('name,role,target,start_epoch,end_epoch\n'
                            'zt,zero,thin,1,11\nlow,cal,both,12,22\nzb,zero,thick,23,33\n')
            self.assertEqual([window['name'] for window in read_windows(path)], ['zt', 'low', 'zb'])

    def test_range_boundary_and_exclusive_routing(self):
        policy={'overall_min_mps':0,'overall_max_mps':10,'crossover_mps':4,'boundary_owner':'thin'}
        self.assertEqual(select_calibration_plate(3.9,policy),'thin')
        self.assertEqual(select_calibration_plate(4,policy),'thin')
        self.assertEqual(select_calibration_plate(4.1,policy),'thick')

    def test_missing_zero_does_not_prevent_loading_other_plate_windows(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'windows.csv'
            with path.open('w',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=['name','role','target','start_epoch','end_epoch'])
                writer.writeheader()
                writer.writerows([
                    {'name':'zero-thin','role':'zero','target':'thin','start_epoch':1,'end_epoch':11},
                    {'name':'low','role':'cal','target':'both','start_epoch':12,'end_epoch':22},])
            self.assertEqual(len(read_windows(path,enabled={'thin':True,'thick':False})),2)
            self.assertEqual(len(read_windows(path,enabled={'thin':True,'thick':True})),2)


if __name__=='__main__':unittest.main()
