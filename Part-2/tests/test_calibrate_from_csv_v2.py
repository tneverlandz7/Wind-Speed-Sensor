import csv
from copy import deepcopy
import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import calibrate_from_csv
from calibrate_from_csv import analyse_run, activate_analysis, analyse_validation_run
from wind.assembly import sheet_identity
from wind.marker_profiles import profiles_from_payload
from wind.plate_calibration import load_bundle
from wind.assembly import build_assembly_profile, make_reference_setup
from wind.sensor_config import load_setup, save_setup
from wind.sensor_runtime import check_session_zero
from test_reference_config import profile_fixture


WINDOWS = [
    ('zero-thick', 'zero', 0, 12, 0, 20),
    ('thick-2', 'cal', 26, 38, 2, 22),
    ('thick-3', 'cal', 39, 51, 3, 24),
    ('thick-val-low', 'val', 65, 77, 3, 24.2),
    ('thick-5', 'cal', 78, 90, 5, 26),
    ('thick-7', 'cal', 91, 103, 7, 29),
    ('thick-9', 'cal', 104, 116, 9, 32),
    ('thick-val', 'val', 117, 129, 7, 29),
]


class OfflineThickPlateCalibrationTests(unittest.TestCase):
    def test_high_speed_fit_validation_and_activation(self):
        windows = WINDOWS + [('high', 'cal', 130, 139, 12, 36)]
        windows = [(name, role, start, end, 13, 38) if name == 'thick-val'
                   else (name, role, start, end, speed, angle)
                   for name, role, start, end, speed, angle in windows]
        with tempfile.TemporaryDirectory() as root, patch.dict(globals(), WINDOWS=windows):
            run, reference = self.create_run(root)
            folder = analyse_run(run, reference)
            active = Path(root) / 'active.json'
            activate_analysis(folder, active, run / 'setup.json')
            curve = load_bundle(active, load_setup(run / 'setup.json'))['curves']['thick']
            self.assertEqual(curve.speed_max, 12)
            self.assertGreater(curve.predict(18), 12)
            self.assertIn('extrapolated', (folder / 'review.txt').read_text())
            stats = json.loads((folder / 'validation.json').read_text())['thick']
            self.assertEqual((stats['count'], stats['rejected_count']), (1, 1))

    def test_combined_uses_separate_zeros_and_preserves_recordings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label, shift in [('old', 0), ('new', 3)]:
                directory = root / label
                directory.mkdir()
                run, ref = self.create_run(directory, angle_shift=shift)
                ref.rename(run / 'reference.csv')
                meta = json.loads((run / 'run.json').read_text())
                (run / 'run.json').write_text(json.dumps(dict(meta, run_id=label)))
                for f in run.iterdir():
                    f.rename(directory / f.name)
            plan = {'new/thick-2': 'exclude', 'new/thick-5': 'val'}
            (root / 'roles.json').write_text(json.dumps(plan))
            folder = calibrate_from_csv.analyse_combined(root)
            points = json.loads((folder / 'points.json').read_text())
            by_name = {p['window_name']: p for p in points}
            self.assertNotIn('new/thick-2', by_name)
            self.assertEqual(by_name['new/thick-5']['role'], 'validation')
            self.assertEqual(by_name['old/thick-5']['mean_angle_deg'], 6)
            self.assertEqual(by_name['new/thick-5']['mean_angle_deg'], 6)
            self.assertIn('thick-5,cal', (root / 'new/windows.csv').read_text())
            active = activate_analysis(folder, root / 'model.json', root / 'new/setup.json')
            self.assertEqual(active['curves']['thick'].baseline_angle, 23)
            self.assertEqual(active['zero_evidence']['thick']['mean_angle_deg'], 23)

    def test_fitted_curve_can_activate_without_usable_validation(self):
        for has_validation in (True, False):
            with self.subTest(has_validation=has_validation), tempfile.TemporaryDirectory() as root:
                run, reference = self.create_run(root)
                if has_validation:
                    path = run / 'readings.csv'
                    start, end = 1065, 1077
                    second_start, second_end = 1117, 1129
                    with path.open(newline='') as stream:
                        rows = list(csv.DictReader(stream))
                    for row in rows:
                        timestamp = float(row['frame_epoch_s'])
                        if start <= timestamp < end or second_start <= timestamp < second_end:
                            row['thick_reference_angle_deg'] = 60
                else:
                    path = run / 'windows.csv'
                    with path.open(newline='') as stream:
                        rows = [row for row in csv.DictReader(stream) if row['role'] != 'val']
                with path.open('w', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
                    writer.writeheader()
                    writer.writerows(rows)

                analysis = analyse_run(run, reference)
                manifest = json.loads((analysis / 'analysis.json').read_text())
                validation = json.loads((analysis / 'validation.json').read_text())['thick']
                self.assertTrue(manifest['activation_ready']['thick'])
                self.assertEqual(validation['count'], 0)
                self.assertEqual(validation['rejected_count'], 2 if has_validation else 0)
                self.assertIsNone(validation['rmse_m_s'])

                active = Path(root) / 'calibration.json'
                setup_path = run / 'setup.json'
                activate_analysis(analysis, active, setup_path=setup_path)
                curve = load_bundle(active, load_setup(setup_path))['curves']['thick']
                self.assertEqual(curve.speeds, (2, 3, 5, 7, 9))

    def test_reference_speed_variation_is_reported_without_rejecting_windows(self):
        for zero_mean, expected in ((1.0, True), (1.01, False)):
            with self.subTest(zero_mean=zero_mean), tempfile.TemporaryDirectory() as root:
                run, reference = self.create_run(root)
                with reference.open(newline='') as stream:
                    rows = list(csv.DictReader(stream))
                for index, row in enumerate(rows):
                    timestamp = float(row['timestamp_epoch'])
                    variation = .5 if index % 2 else -.5
                    if 1000 <= timestamp < 1012:
                        row['value_raw_mps'] = zero_mean + variation
                    elif 1026 <= timestamp < 1038 or 1065 <= timestamp < 1077:
                        row['value_raw_mps'] = float(row['value_raw_mps']) + variation
                with reference.open('w', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
                    writer.writeheader()
                    writer.writerows(rows)

                analysis = analyse_run(run, reference)
                windows = {row['name']: row for row in
                           json.loads((analysis / 'summary.json').read_text())['windows']}
                zero = windows['zero-thick']
                self.assertEqual(zero['accepted'], expected)
                self.assertAlmostEqual(zero['reference_speed_m_s'], zero_mean)
                self.assertAlmostEqual(zero['reference_std_m_s'], .5)
                self.assertTrue(zero['reference_unsteady'])
                if expected:
                    for name in ('thick-2', 'thick-val-low'):
                        self.assertTrue(windows[name]['accepted'])
                        self.assertTrue(windows[name]['reference_unsteady'])
                else:
                    self.assertEqual(zero['reason'], 'zero reference is not near zero')

    def test_calibration_allows_two_degree_fluctuations_and_zero_stays_strict(self):
        with tempfile.TemporaryDirectory() as root:
            for name, start, end, expected in (('thick-2', 1026, 1038, True), ('zero-thick', 1000, 1012, False)):
                with self.subTest(window=name), tempfile.TemporaryDirectory(dir=root) as case:
                    run, reference = self.create_run(case)
                    path = run / 'readings.csv'
                    with path.open(newline='') as stream:
                        rows = list(csv.DictReader(stream))
                    for index, row in enumerate(rows):
                        if start <= float(row['frame_epoch_s']) < end:
                            angle = float(row['thick_reference_angle_deg'])
                            row['thick_reference_angle_deg'] = angle + (2 if index % 2 else -2)
                    with path.open('w', newline='') as stream:
                        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
                        writer.writeheader()
                        writer.writerows(rows)
                    result = analyse_run(run, reference)
                    windows = json.loads((result / 'summary.json').read_text())['windows']
                    window = next(window for window in windows if window['name'] == name)
                    self.assertEqual(window['accepted'], expected)
                    self.assertAlmostEqual(window['std_angle_deg'], 2)

    def test_reviewed_curves_work_through_live_entry_point_and_realign_independently(self):
        from wind.plate_calibration import load_bundle
        from wind.assembly import make_reference_setup
        from wind.tracking import detect_reference_markers
        from wind.sensor_config import load_setup, tracking_config
        from test_sensor_session_v2 import SingleFrameCamera
        from test_reference_tracking import assembly
        from wind_sensor import run_sensor
        import numpy as np

        def measure(root, setup, model, frame):
            camera = SingleFrameCamera()
            camera.frame = frame
            path = run_sensor(camera, setup, load_bundle(model, setup), root, preview=False)
            with path.open(newline='') as stream:
                return next(csv.DictReader(stream))

        with tempfile.TemporaryDirectory() as root:
            setup = profile_fixture()
            frame = assembly()
            result = detect_reference_markers(frame, tracking_config(setup))
            shift = result.plates['thick'].reference_angle_deg - 29
            run, reference = self.create_run(root, angle_shift=shift)
            analysis = analyse_run(run, reference)
            model = Path(root) / 'calibration.json'
            activate_analysis(analysis, model, setup_path=run / 'setup.json')
            setup = load_setup(run / 'setup.json')
            row = measure(root, setup, model, frame)
            self.assertAlmostEqual(float(row['thick_wind_speed_m_s']), 7)
            hidden = frame.copy()
            hidden[150:171, 200:241] = 0
            row = measure(root, setup, model, hidden)
            self.assertEqual(row['thick_model_status'], 'not_visible')

            geometry = dict(setup['session_geometry'], yellow=[104, 160], red=[104, 40])
            moved = make_reference_setup(setup['profile'], geometry)
            moved_frame = np.roll(frame, 4, axis=1)
            row = measure(root, moved, model, moved_frame)
            self.assertEqual(row['thick_model_status'], 'zero check required')
            baseline = load_bundle(model, moved)['curves']['thick'].baseline_angle
            moved['zero_checks'] = {'thick': dict(setup_id=moved['setup_id'], mean_angle_deg=baseline,
                                                 valid_count=30, valid_fraction=1, std_angle_deg=0)}
            row = measure(root, moved, model, moved_frame)
            self.assertAlmostEqual(float(row['thick_wind_speed_m_s']), 7)

    def test_tampered_assembly_cannot_be_fitted(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            path = run / 'run.json'
            metadata = json.loads(path.read_text())
            metadata['sheet']['plates']['thick'][-1] = 7
            path.write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, 'assembly'):
                analyse_run(run, reference)

    def test_calibration_reports_fit_quality_for_each_plate(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            path = run / 'readings.csv'
            with path.open(newline='') as stream:
                reader = csv.DictReader(stream)
                fields = reader.fieldnames + ['thick_boundary_residual_px', 'thick_source']
                rows = list(reader)
            for row in rows:
                row.update(thick_boundary_residual_px=.5, thick_source='quadrilateral')
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            analysis = analyse_run(run, reference)
            windows = json.loads((analysis / 'summary.json').read_text())['windows']
            self.assertEqual(windows[0]['thick_mean_boundary_residual_px'], .5)
            self.assertEqual(windows[0]['thick_quadrilateral_fraction'], 1)

    def test_clock_step_and_obsolete_recording_cannot_be_fitted(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            path = run / 'run.json'
            metadata = json.loads(path.read_text())
            anchor = metadata['final_clock_anchor']
            anchor['epoch_ns'] += 200_000_000
            anchor['offset_ns'] += 200_000_000
            path.write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, 'clock step'):
                analyse_run(run, reference)
            metadata['schema_version'] = 1
            path.write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, 'Unsupported run'):
                analyse_run(run, reference)

    def test_ambiguous_old_angle_column_names_are_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            readings = run / 'readings.csv'
            readings.write_text(readings.read_text().replace('_reference_angle_deg', '_angle_deg'))
            with self.assertRaisesRegex(ValueError, 'missing columns'):
                analyse_run(run, reference)

    def test_activation_preserves_malformed_current_bundle_for_inspection(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            analysis = analyse_run(run, reference)
            active = Path(root) / 'active.json'
            active.write_text('{"version": 2}')
            with self.assertRaises(ValueError):
                activate_analysis(analysis, active, setup_path=run / 'setup.json')
            self.assertEqual(active.read_text(), '{"version": 2}')
            newer = '{"version": 4, "ranges": {}, "curves": {}}'
            active.write_text(newer)
            with self.assertRaisesRegex(ValueError, 'newer'):
                activate_analysis(analysis, active, setup_path=run / 'setup.json')
            self.assertEqual(active.read_text(), newer)

    def test_missing_zero_blocks_curve(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            path = run / 'windows.csv'
            with path.open(newline='') as stream:
                reader = csv.DictReader(stream)
                rows = [row for row in reader if row['name'] != 'zero-thick']
                fields = reader.fieldnames
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            analysis = analyse_run(run, reference)
            summary = json.loads((analysis / 'summary.json').read_text())
            windows = {row['name']: row for row in summary['windows']}
            self.assertFalse(windows['thick-5']['accepted'])
            self.assertIn('thick zero', windows['thick-5']['reason'])
            self.assertFalse((analysis / 'calibration.json').exists())

    def test_reviewed_activation_replaces_obsolete_model(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            analysis = analyse_run(run, reference)
            active = Path(root) / 'active.json'
            active.write_text('{"version": 1}')
            activate_analysis(analysis, active, setup_path=run / 'setup.json')
            self.assertEqual(set(json.loads(active.read_text())['curves']), {'thick'})

    def test_validation_only_uses_saved_curves_and_preserves_active_bytes(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            analysis = analyse_run(run, reference)
            model = analysis / 'calibration.json'
            original = model.read_bytes()
            with self.assertRaisesRegex(ValueError, 'validation'):
                analyse_validation_run(run, reference, model)
            path = run / 'windows.csv'
            with path.open(newline='') as stream:
                reader = csv.DictReader(stream)
                rows = [row for row in reader if row['role'] == 'val']
                fields = reader.fieldnames
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            report = analyse_validation_run(run, reference, model)
            self.assertEqual((report / 'inputs' / 'calibration.json').read_bytes(), original)
            self.assertEqual(model.read_bytes(), original)
            self.assertEqual(json.loads((report / 'validation.json').read_text())['thick']['count'], 2)

    def create_run(self, root, angle_shift=0):
        root = Path(root)
        run = root / 'run'
        run.mkdir()
        setup = profile_fixture()
        save_setup(run / 'setup.json', setup)
        offset = 1_000_000_000_000
        sheet = dict(name='thick plate', plates={'thick': [70, 60, 3.0]})
        metadata = dict(schema_version=3, run_id='synthetic-v3', state='complete',
            setup_id=setup['setup_id'], calibration_ranges=setup['calibration_ranges'],
            started_epoch_s=1000., ended_epoch_s=1140., pi_boot_id='boot', sample_count=1401,
            sheet=sheet, sheet_id=sheet_identity(sheet),
            clock_anchor={'epoch_ns':offset,'boot_ns':offset,'offset_ns':0,'uncertainty_s':0.001},
            final_clock_anchor={'epoch_ns':offset+140_000_000_000,'boot_ns':offset+140_000_000_000,
                                'offset_ns':0,'uncertainty_s':0.001})
        (run / 'run.json').write_text(json.dumps(metadata))
        with (run / 'windows.csv').open('w', newline='') as stream:
            writer=csv.DictWriter(stream, fieldnames=['name','role','target','start_epoch','end_epoch'])
            writer.writeheader()
            for name, role, start, end, *_ in WINDOWS:
                writer.writerow(dict(name=name,role=role,target='thick',start_epoch=1000+start,end_epoch=1000+end))
        with (run / 'readings.csv').open('w', newline='') as stream:
            fields=['sensor_timestamp_ns','frame_epoch_s','exposure_us','thick_reference_angle_deg','thick_status','skipped_frames']
            writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
            for index in range(1401):
                t=index/10
                thick=20.
                for _,_,start,end,_,thick_angle in WINDOWS:
                    if start <= t < end:
                        thick=thick_angle
                        break
                epoch=1000+t
                writer.writerow(dict(sensor_timestamp_ns=round((epoch+.001)*1e9),
                    frame_epoch_s=epoch,exposure_us=1000,
                    thick_reference_angle_deg=thick+angle_shift,thick_status='ok',skipped_frames=0))
        reference=root/'reference.csv'
        with reference.open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=['timestamp_epoch','value_raw_mps']);writer.writeheader()
            for index in range(1401):
                t=index/10;speed=0.
                for _,_,start,end,reading,*_ in WINDOWS:
                    if start <= t < end:
                        speed=reading;break
                writer.writerow({'timestamp_epoch':1000+t,'value_raw_mps':speed})
        return run,reference

    def test_analysis_builds_one_curve_across_measured_reference_range(self):
        with tempfile.TemporaryDirectory() as root:
            run,reference=self.create_run(root)
            analysis=analyse_run(run,reference)
            bundle=json.loads((analysis/'calibration.json').read_text())
            self.assertEqual(set(bundle['curves']),{'thick'})
            self.assertEqual(bundle['curves']['thick']['speeds'],[2,3,5,7,9])
            manifest = json.loads((analysis / 'analysis.json').read_text())
            self.assertEqual(manifest['uncovered_mps'][0], [0, 2])
            self.assertEqual(manifest['uncovered_mps'][1], [9, 10])
            report=json.loads((analysis/'validation.json').read_text())
            self.assertEqual(report['thick']['count'],2)
            from wind.plate_calibration import load_bundle
            from wind.sensor_config import load_setup
            from wind.sensor_runtime import check_session_zero
            setup = load_setup(run / 'setup.json')
            loaded = load_bundle(analysis / 'calibration.json', setup)
            self.assertTrue(all(check_session_zero(setup, loaded, curve)
                                for curve in loaded['curves'].values()))
            ET.parse(analysis/'thick_calibration.svg')

    def test_activated_bundle_survives_daily_alignment_change_but_not_geometry_change(self):
        with tempfile.TemporaryDirectory() as root:
            run,reference=self.create_run(root)
            analysis=analyse_run(run,reference)
            active=Path(root)/'active.json'
            activate_analysis(analysis,active,setup_path=run/'setup.json')
            setup=json.loads((run/'setup.json').read_text())
            from wind.assembly import make_reference_setup
            geometry=dict(setup['session_geometry']);geometry['yellow']=list(geometry['yellow'])
            geometry['yellow'][0]+=2;geometry['red']=list(geometry['red']);geometry['red'][0]+=2
            moved=make_reference_setup(setup['profile'],geometry)
            (run/'moved_setup.json').write_text(json.dumps(moved))
            activate_analysis(analysis,Path(root)/'active-again.json',setup_path=run/'moved_setup.json')
            from copy import deepcopy
            broken_profile=deepcopy(setup['profile'])
            broken_profile['plates']['thick']['template']['radius_ratio']*=1.1
            with self.assertRaises(ValueError):
                make_reference_setup(broken_profile,setup['session_geometry'])
            setup['plate_ids']['thick']='wrong'
            (run/'wrong_setup.json').write_text(json.dumps(setup))
            with self.assertRaises(ValueError):
                activate_analysis(analysis,Path(root)/'wrong-active.json',setup_path=run/'wrong_setup.json')

    def test_reanalysis_accepts_changed_red_area_at_green_distance_limit(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            recorded = load_setup(run / 'setup.json')
            current = self.relearned_setup(recorded, green_radius_scale=1.50, red_area_scale=2)
            setup_path = Path(root) / 'sensor_setup.json'
            save_setup(setup_path, current)
            active = Path(root) / 'calibration.json'
            analysis = analyse_run(run, reference)
            activate_analysis(analysis, active, setup_path=run / 'setup.json')
            archived = (analysis / 'calibration.json').read_bytes()
            setup_bytes = setup_path.read_bytes()
            self.assertNotEqual(current['plate_ids'], recorded['plate_ids'])

            with (
                patch.object(calibrate_from_csv, 'MODEL_PATH', active),
                patch.object(calibrate_from_csv, 'SETUP_PATH', setup_path),
                patch('builtins.input', side_effect=[str(run), str(reference), '', '', '', 'Y']),
            ):
                new_analysis = calibrate_from_csv.main()

            bundle = load_bundle(active, current)
            original = load_bundle(analysis / 'calibration.json', recorded)
            curve = bundle['curves']['thick']
            self.assertEqual(curve.angles, original['curves']['thick'].angles)
            self.assertEqual(curve.speeds, original['curves']['thick'].speeds)
            self.assertEqual(curve.baseline_angle, original['curves']['thick'].baseline_angle)
            self.assertFalse(check_session_zero(current, bundle, curve))
            self.assertEqual((analysis / 'calibration.json').read_bytes(), archived)
            self.assertEqual((new_analysis / 'calibration.json').read_bytes(), archived)
            self.assertEqual(setup_path.read_bytes(), setup_bytes)

    def test_reanalysis_keeps_old_curve_if_marker_geometry_changed(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            recorded = load_setup(run / 'setup.json')
            analysis = analyse_run(run, reference)
            active = Path(root) / 'calibration.json'
            activate_analysis(analysis, active, setup_path=run / 'setup.json')
            previous = active.read_bytes()
            for changes, marker in [({'green_radius_scale': 1.51}, 'green'),
                                    ({'green_radius_scale': .49}, 'green'),
                                    ({'orange_area_scale': 1.40}, 'orange')]:
                with self.subTest(marker=marker):
                    current = self.relearned_setup(recorded, **changes)
                    setup_path = Path(root) / 'sensor_setup.json'
                    save_setup(setup_path, current)
                    with self.assertRaisesRegex(ValueError, marker):
                        activate_analysis(analysis, active, setup_path=setup_path)
                    self.assertEqual(active.read_bytes(), previous)

    @staticmethod
    def relearned_setup(recorded, *, green_radius_scale=1, red_area_scale=1, orange_area_scale=1):
        profile = recorded['profile']
        shared = profile['shared']
        controls = dict(recorded['controls'], ExposureTime=1500)
        profiles = profiles_from_payload(profile['roles'], controls)
        template = deepcopy(profile['plates']['thick']['template'])
        template['radius_ratio'] *= green_radius_scale
        for corner in template['corners']:
            corner[0] += template['radius_ratio'] - profile['plates']['thick']['template']['radius_ratio']
        fixed_areas = dict(shared['fixed_area_ratios'])
        fixed_areas['red'] *= red_area_scale
        fixed_areas['yellow'] *= orange_area_scale
        new_profile = build_assembly_profile(profiles, {'thick': template}, fixed_areas,
                                             camera=dict(shared['camera'], controls=controls))
        geometry = dict(recorded['session_geometry'], yellow=[116, 160], red=[116, 22], roi_corners=None)
        return make_reference_setup(new_profile, geometry)

    def test_missing_selected_plate_never_falls_back_to_the_other_plate(self):
        with tempfile.TemporaryDirectory() as root:
            run,reference=self.create_run(root)
            path=run/'readings.csv'
            with path.open(newline='') as stream: rows=list(csv.DictReader(stream));fields=rows[0].keys()
            for row in rows:
                if 1078.5 <= float(row['frame_epoch_s']) < 1090.5:
                    row['thick_status']='not_visible';row['thick_reference_angle_deg']=''
            with path.open('w',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(rows)
            analysis=analyse_run(run,reference)
            summary=json.loads((analysis/'summary.json').read_text())
            five=next(window for window in summary['windows'] if window['name']=='thick-5')
            self.assertFalse(five['accepted'])
            self.assertEqual(five['selected_plate'],'thick')
            self.assertIn('thick:',five['reason'])
            points=json.loads((analysis/'points.json').read_text())
            self.assertFalse(any(point['window_name']=='thick-5' for point in points))
            bundle=json.loads((analysis/'calibration.json').read_text())
            self.assertEqual(set(bundle['curves']),{'thick'})

if __name__=='__main__':
    unittest.main()
