import csv
import json
import sys
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from calibrate_from_csv import analyse_run, activate_analysis, analyse_validation_run
from calibration_recording import sheet_identity
from sensor_config import save_setup
from test_reference_config import profile_fixture


WINDOWS = [
    ('zero-thin', 'zero', 'thin', 0, 12, 0, 10, 20),
    ('zero-thick', 'zero', 'thick', 13, 25, 0, 10, 20),
    ('thin-2', 'cal', 'both', 26, 38, 2, 12, 23),
    ('thin-3', 'cal', 'both', 39, 51, 3, 14, 25),
    ('thin-39', 'cal', 'both', 52, 64, 3.9, 16, 27),
    ('thin-val', 'val', 'both', 65, 77, 3, 14.2, 25),
    ('thick-5', 'cal', 'both', 78, 90, 5, 16, 23),
    ('thick-7', 'cal', 'both', 91, 103, 7, 18, 26),
    ('thick-9', 'cal', 'both', 104, 116, 9, 20, 30),
    ('thick-val', 'val', 'both', 117, 129, 7, 18.2, 26),
]


class OfflineTwoPlateCalibrationTests(unittest.TestCase):
    def test_reviewed_curves_work_through_live_entry_point_and_realign_independently(self):
        from plate_calibration import load_bundle
        from reference_config import make_reference_setup
        from reference_tracking import detect_reference_markers
        from sensor_config import load_setup, tracking_config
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
            shifts = (result.plates['thin'].reference_angle_deg - 14,
                      result.plates['thick'].reference_angle_deg - 26)
            run, reference = self.create_run(root, angle_shifts=shifts)
            analysis = analyse_run(run, reference)
            model = Path(root) / 'calibration.json'
            activate_analysis(analysis, model, setup_path=run / 'setup.json')
            setup = load_setup(run / 'setup.json')
            row = measure(root, setup, model, frame)
            self.assertAlmostEqual(float(row['thin_wind_speed_m_s']), 3)
            self.assertAlmostEqual(float(row['thick_wind_speed_m_s']), 7)
            thin_only = make_reference_setup(setup['profile'], {'thin': True, 'thick': False},
                                             setup['session_geometry'], setup['calibration_ranges'])
            row = measure(root, thin_only, model, frame)
            self.assertAlmostEqual(float(row['thin_wind_speed_m_s']), 3)
            self.assertEqual(row['thick_model_status'], 'disabled')
            hidden_blue = frame.copy()
            hidden_blue[210:231, 240:281] = 0
            row = measure(root, setup, model, hidden_blue)
            self.assertAlmostEqual(float(row['thin_wind_speed_m_s']), 3)
            self.assertEqual(row['thick_model_status'], 'not_visible')

            moved_geometry = dict(setup['session_geometry'], yellow=[104, 160], red=[104, 40])
            moved = make_reference_setup(setup['profile'], setup['enabled'], moved_geometry,
                                         setup['calibration_ranges'])
            moved_frame = np.roll(frame, 4, axis=1)
            row = measure(root, moved, model, moved_frame)
            self.assertEqual(row['thin_model_status'], 'zero check required')
            baseline = load_bundle(model, moved)['curves']['thin'].baseline_angle
            moved['zero_checks'] = {'thin': dict(setup_id=moved['setup_id'], mean_angle_deg=baseline,
                                                 valid_count=30, valid_fraction=1, std_angle_deg=0)}
            row = measure(root, moved, model, moved_frame)
            self.assertAlmostEqual(float(row['thin_wind_speed_m_s']), 3)
            self.assertEqual(row['thick_model_status'], 'zero check required')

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
                fields = reader.fieldnames + ['thin_boundary_residual_px', 'thick_boundary_residual_px']
                rows = list(reader)
            for row in rows:
                row.update(thin_boundary_residual_px=.25, thick_boundary_residual_px=.5)
            with path.open('w', newline='') as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            analysis = analyse_run(run, reference)
            windows = json.loads((analysis / 'summary.json').read_text())['windows']
            self.assertEqual(windows[0]['thin_mean_boundary_residual_px'], .25)
            self.assertEqual(windows[0]['thick_mean_boundary_residual_px'], .5)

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

    def test_missing_thick_zero_does_not_block_thin_curve(self):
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
            self.assertTrue(windows['thin-2']['accepted'])
            self.assertFalse(windows['thick-5']['accepted'])
            self.assertIn('thick zero', windows['thick-5']['reason'])
            self.assertEqual(set(json.loads((analysis / 'calibration.json').read_text())['curves']), {'thin'})

    def test_reviewed_activation_replaces_obsolete_model(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            analysis = analyse_run(run, reference)
            active = Path(root) / 'active.json'
            active.write_text('{"version": 1}')
            activate_analysis(analysis, active, setup_path=run / 'setup.json')
            self.assertEqual(set(json.loads(active.read_text())['curves']), {'thin', 'thick'})

    def test_saved_capture_can_be_routed_again_with_a_different_crossover(self):
        with tempfile.TemporaryDirectory() as root:
            run, reference = self.create_run(root)
            ranges = dict(overall_min_mps=0, overall_max_mps=10,
                          crossover_mps=3.5, boundary_owner='thin')
            report = analyse_run(run, reference, range_policy=ranges)
            summary = json.loads((report / 'summary.json').read_text())
            point = next(row for row in summary['windows'] if row['name'] == 'thin-39')
            self.assertEqual(point['selected_plate'], 'thick')
            self.assertEqual(json.loads((run / 'run.json').read_text())['calibration_ranges']['crossover_mps'], 4)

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
            self.assertEqual(json.loads((report / 'validation.json').read_text())['thick']['count'], 1)

    def create_run(self, root, angle_shifts=(0, 0)):
        root = Path(root)
        run = root / 'run'
        run.mkdir()
        setup = profile_fixture()
        save_setup(run / 'setup.json', setup)
        offset = 1_000_000_000_000
        sheet = dict(name='two-plate assembly', plates={'thin': [70, 60, 1.5], 'thick': [70, 60, 3.0]})
        metadata = dict(schema_version=2, run_id='synthetic-v2', state='complete',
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
            for name, role, target, start, end, *_ in WINDOWS:
                writer.writerow(dict(name=name,role=role,target=target,start_epoch=1000+start,end_epoch=1000+end))
        with (run / 'readings.csv').open('w', newline='') as stream:
            fields=['sensor_timestamp_ns','frame_epoch_s','exposure_us','thin_reference_angle_deg','thin_status',
                    'thick_reference_angle_deg','thick_status','skipped_frames']
            writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
            for index in range(1401):
                t=index/10
                thin,thick=10.,20.
                for _,_,_,start,end,_,thin_angle,thick_angle in WINDOWS:
                    if start <= t < end:
                        thin,thick=thin_angle,thick_angle
                        break
                epoch=1000+t
                writer.writerow(dict(sensor_timestamp_ns=round((epoch+.001)*1e9),
                    frame_epoch_s=epoch,exposure_us=1000,thin_reference_angle_deg=thin+angle_shifts[0],thin_status='ok',
                    thick_reference_angle_deg=thick+angle_shifts[1],thick_status='ok',skipped_frames=0))
        reference=root/'reference.csv'
        with reference.open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=['timestamp_epoch','value_raw_mps']);writer.writeheader()
            for index in range(1401):
                t=index/10;speed=0.
                for _,_,_,start,end,reading,*_ in WINDOWS:
                    if start <= t < end:
                        speed=reading;break
                writer.writerow({'timestamp_epoch':1000+t,'value_raw_mps':speed})
        return run,reference

    def test_analysis_builds_both_curves_from_measured_reference_ranges(self):
        with tempfile.TemporaryDirectory() as root:
            run,reference=self.create_run(root)
            analysis=analyse_run(run,reference)
            bundle=json.loads((analysis/'calibration.json').read_text())
            self.assertEqual(set(bundle['curves']),{'thin','thick'})
            self.assertEqual(bundle['curves']['thin']['speeds'][:3],[0,2,3])
            self.assertAlmostEqual(bundle['curves']['thin']['speeds'][3],3.9)
            self.assertEqual(bundle['curves']['thick']['speeds'],[5,7,9])
            manifest = json.loads((analysis / 'analysis.json').read_text())
            self.assertAlmostEqual(manifest['uncovered_mps'][0][0], 3.9)
            self.assertEqual(manifest['uncovered_mps'][0][1], 5)
            self.assertEqual(manifest['uncovered_mps'][1], [9, 10])
            report=json.loads((analysis/'validation.json').read_text())
            self.assertEqual(report['thin']['count'],1)
            self.assertEqual(report['thick']['count'],1)
            from plate_calibration import load_bundle
            from sensor_config import load_setup
            from sensor_runtime import check_session_zero
            setup = load_setup(run / 'setup.json')
            loaded = load_bundle(analysis / 'calibration.json', setup)
            self.assertTrue(all(check_session_zero(setup, loaded, curve)
                                for curve in loaded['curves'].values()))
            ET.parse(analysis/'thin_calibration.svg')
            ET.parse(analysis/'thick_calibration.svg')

    def test_activated_bundle_survives_daily_alignment_change_but_not_geometry_change(self):
        with tempfile.TemporaryDirectory() as root:
            run,reference=self.create_run(root)
            analysis=analyse_run(run,reference)
            active=Path(root)/'active.json'
            activate_analysis(analysis,active,setup_path=run/'setup.json')
            setup=json.loads((run/'setup.json').read_text())
            from reference_config import make_reference_setup
            geometry=dict(setup['session_geometry']);geometry['yellow']=list(geometry['yellow'])
            geometry['yellow'][0]+=2;geometry['red']=list(geometry['red']);geometry['red'][0]+=2
            moved=make_reference_setup(setup['profile'],setup['enabled'],geometry,setup['calibration_ranges'])
            (run/'moved_setup.json').write_text(json.dumps(moved))
            activate_analysis(analysis,Path(root)/'active-again.json',setup_path=run/'moved_setup.json')
            from copy import deepcopy
            broken_profile=deepcopy(setup['profile'])
            broken_profile['plates']['thin']['template']['radius_ratio']*=1.1
            with self.assertRaises(ValueError):
                make_reference_setup(broken_profile,setup['enabled'],setup['session_geometry'],setup['calibration_ranges'])
            setup['plate_ids']['thin']='wrong'
            (run/'wrong_setup.json').write_text(json.dumps(setup))
            with self.assertRaises(ValueError):
                activate_analysis(analysis,Path(root)/'wrong-active.json',setup_path=run/'wrong_setup.json')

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
            self.assertEqual(set(bundle['curves']),{'thin'})

    def test_activating_one_plate_preserves_the_other_plate_curve(self):
        self.assert_other_plate_preserved(retune_blue=False)

    def test_replacing_thin_curve_preserves_incompatible_blue_curve_on_disk(self):
        self.assert_other_plate_preserved(retune_blue=True)

    def assert_other_plate_preserved(self, retune_blue):
        with tempfile.TemporaryDirectory() as root:
            run,reference=self.create_run(root)
            initial=analyse_run(run,reference)
            active=Path(root)/'active.json'
            activate_analysis(initial,active,setup_path=run/'setup.json')
            setup=json.loads((run/'setup.json').read_text())
            from reference_config import build_assembly_profile, make_reference_setup
            from marker_profiles import profiles_from_payload
            from dataclasses import replace
            profile = setup['profile']
            if retune_blue:
                profiles = profiles_from_payload(profile['roles'], setup['controls'])
                profiles.blue = replace(profiles.blue, close_gap=1)
                profile = build_assembly_profile(
                    profiles, {plate: item['template'] for plate, item in profile['plates'].items()},
                    profile['shared']['fixed_area_ratios'], camera=profile['shared']['camera'])
            thin_only=make_reference_setup(profile,{'thin':True,'thick':False},
                                           setup['session_geometry'],setup['calibration_ranges'])
            (run/'setup.json').write_text(json.dumps(thin_only))
            metadata=json.loads((run/'run.json').read_text());metadata['setup_id']=thin_only['setup_id']
            (run/'run.json').write_text(json.dumps(metadata))
            window_path=run/'windows.csv'
            with window_path.open(newline='') as stream:
                fields=csv.DictReader(stream);rows=[row for row in fields if row['name'] in ('zero-thin','thin-2','thin-3','thin-39','thin-val')]
                columns=fields.fieldnames
            with window_path.open('w',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader();writer.writerows(rows)
            replacement=analyse_run(run,reference)
            activate_analysis(replacement,active,setup_path=run/'setup.json')
            bundle=json.loads(active.read_text())
            self.assertEqual(set(bundle['curves']),{'thin','thick'})
            self.assertEqual(bundle['curves']['thick']['profile_id'], setup['plate_ids']['thick'])
            if retune_blue:
                from plate_calibration import load_bundle
                self.assertEqual(set(load_bundle(active, thin_only, keep_compatible=True)['curves']), {'thin'})


if __name__=='__main__':
    unittest.main()
