import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import test_calibrate_from_csv_v2 as fixtures
import calibrate_from_csv as cli
from wind.plate_calibration import PlateCurve


class Stage4Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run, self.ref = fixtures.OfflineThickPlateCalibrationTests().create_run(temp.name)

    def test_roles_and_decline(self):
        original = (self.run/'windows.csv').read_bytes()
        active = self.run/'active.json'
        active.write_bytes(b'untouched')
        answers = [str(self.run), str(self.ref), '', '', '1', 'bad', '99', '3', '4', '', '', 'yes', 'n']
        output = io.StringIO()
        with patch('builtins.input', side_effect=answers) as prompt, patch.object(cli, 'MODEL_PATH', active), redirect_stdout(output):
            folder = cli.main()
        self.assertEqual(prompt.call_count, len(answers))
        self.assertEqual(active.read_bytes(), b'untouched')
        for p in (self.run, folder/'inputs'):
            self.assertEqual((p/'windows.csv').read_bytes(), original)
        rows = json.loads((folder/'summary.json').read_text())['windows']
        self.assertEqual([r['role'] for r in rows[:4]], ['zero', 'cal', 'val', 'cal'])
        self.assertIn('Retrospective', (folder/'review.txt').read_text())
        self.assertIn('Y/N', output.getvalue())
        self.assertIn('Validation', (folder/'thick_calibration.svg').read_text())

    def test_short_unstable_nonzero_but_insufficient_samples_excluded(self):
        p = self.run/'windows.csv'
        p.write_text(p.read_text().replace('1026,1038','1026,1031').replace('1065,1077','1065,1068'))
        p = self.run/'readings.csv'
        with p.open() as stream:
            rows = list(csv.DictReader(stream))
        for i,r in enumerate(rows):
            if 1026 <= float(r['frame_epoch_s']) < 1031:
                r['thick_reference_angle_deg'] = 22 + (3 if i%2 else -3)
        with p.open('w',newline='') as stream:
            w=csv.DictWriter(stream,fieldnames=rows[0].keys())
            w.writeheader()
            w.writerows(rows)
        folder=cli.analyse_run(self.run,self.ref)
        windows=json.loads((folder/'summary.json').read_text())['windows']
        self.assertTrue(windows[1]['accepted'])
        self.assertFalse(windows[3]['accepted'])
        report=(folder/'review.txt').read_text()
        for message in ('short','unstable','insufficient valid','EXCLUDED'):
            self.assertIn(message,report)

    def test_validation_boundaries_and_estimate(self):
        curve=PlateCurve('thick','id',0,(10,20,30),(2,4,6),2,6)
        points=[dict(plate='thick',selected_plate='thick',role='validation',
                     mean_angle_deg=a,reference_speed_m_s=v,window_name=str(i))
                for i,(a,v) in enumerate([(5,1),(10,2),(30,6),(31,5),(15,7)])]
        details=cli.validation_details(points,{'thick':curve})
        self.assertAlmostEqual(details[0]['prediction'],2**.5)
        self.assertIn('estimate',details[0]['status'])
        self.assertAlmostEqual(details[3]['prediction'], 38**.5)
        self.assertEqual(details[3]['status'], 'extrapolated')
        report=cli.validation_report(points,{'thick':curve})['thick']
        self.assertEqual((report['count'],report['rejected_count'],report['bias_m_s']),(2,3,0))

    def test_interpolation_comparison_does_not_change_predictor(self):
        angles=[17.744,21.475,36.681,65.477]
        speeds=[3.017,4.089,6.023,9.992]
        for i, expected, linear in [(1,3.802,3.609),(2,6.741,6.129)]:
            x=angles[:i]+angles[i+1:]
            v=speeds[:i]+speeds[i+1:]
            curve=PlateCurve('thick','id',0,x,v,v[0],v[-1])
            f=(angles[i]-x[i-1])/(x[i]-x[i-1])
            self.assertAlmostEqual(v[i-1]+f*(v[i]-v[i-1]),linear,delta=.002)
            self.assertAlmostEqual(curve.predict(angles[i]),expected,delta=.002)

    def test_missing_zero_and_incompatible_validation_model(self):
        folder = cli.analyse_run(self.run, self.ref)
        data = json.loads((folder/'calibration.json').read_text())
        data['plate_ids']['thick'] = data['curves']['thick']['profile_id'] = 'other'
        model = self.run/'incompatible.json'
        model.write_text(json.dumps(data))
        windows = self.run/'windows.csv'
        lines = windows.read_text().splitlines()
        windows.write_text('\n'.join([lines[0]] + [line for line in lines if ',val,' in line]))
        failed = cli.analyse_run(self.run, self.ref)
        self.assertIn('accepted zero',json.loads((failed/'analysis.json').read_text())['fit_errors']['thick'])
        with self.assertRaisesRegex(ValueError,'compatible.*curve'):
            cli.analyse_validation_run(self.run, self.ref, model)

    def test_undo_preserves_original_fit_and_csv_layout(self):
        default = cli.analyse_run(self.run,self.ref)
        with patch('builtins.input',side_effect=['2','2','']), redirect_stdout(io.StringIO()):
            same = cli.analyse_run(self.run,self.ref,interactive=True)
        for name in ('windows_summary.csv','points.csv','validation.json','calibration.json'):
            self.assertEqual((default/name).read_bytes(),(same/name).read_bytes())
        self.assertNotIn('Retrospective',(same/'review.txt').read_text())

    def test_skips_count_only_inside_trimmed_window_even_on_invalid_frames(self):
        path = self.run/'readings.csv'
        with path.open() as stream:
            rows = list(csv.DictReader(stream))
        for row in rows:
            t = float(row['frame_epoch_s'])
            row['skipped_frames'] = {1026.4: 9, 1026.5: 7, 1027: 2, 1037.5: 8}.get(t, 0)
            if t == 1027:
                row['thick_status'] = 'not_visible'
                row['thick_reference_angle_deg'] = ''
        with path.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
        folder = cli.analyse_run(self.run, self.ref)
        with (folder/'windows_summary.csv').open() as stream:
            windows = list(csv.DictReader(stream))
        self.assertEqual(windows[1]['skipped_frames'], '9')
        self.assertEqual(windows[2]['skipped_frames'], '0')

    def test_review_counts_and_excluded_quality(self):
        path = self.run/'windows.csv'
        path.write_text(path.read_text().replace('1065,1077','1065,1068').replace('1117,1129','1117,'))
        output = io.StringIO()
        with patch('builtins.input',side_effect=['2','']), redirect_stdout(output):
            folder = cli.analyse_run(self.run,self.ref,interactive=True)
        self.assertIn('CAL 5    VAL 0', output.getvalue())
        report = (folder/'review.txt').read_text()
        self.assertIn('CAL 4    VAL 1', report)
        self.assertRegex(report, r'thick-val-low .*2\.00s.*100\.0%.*EXCLUDED')
        self.assertRegex(report, r'thick-val +val .*--.*EXCLUDED.*unfinished')

    def test_zero_calibration_levels_displayed(self):
        with patch('builtins.input',side_effect=['2','3','5','6','7','']), redirect_stdout(io.StringIO()) as output:
            cli.analyse_run(self.run,self.ref,interactive=True)
        self.assertIn('0 distinct positive calibration levels',output.getvalue())
