import importlib.util
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from marker_profiles import MarkerProfiles
from test_reference_tracking import templates


def profile_fixture():
    from reference_config import build_assembly_profile, make_reference_setup
    profiles=MarkerProfiles(controls={'ExposureTime':1000,'AnalogueGain':1.,'ColourGains':(1.2,1.4)})
    profile=build_assembly_profile(profiles,templates(),{'yellow':.016,'red':.016},frame_size=(360,320))
    geometry={'yellow':[100,160],'red':[100,40],'roi':[0,0,360,320],'roi_corners':None}
    return make_reference_setup(profile,{'thin':True,'thick':True},geometry,
                                ranges={'crossover_mps':4.,'boundary_owner':'thin'})


class ConfigTests(unittest.TestCase):
    def test_crop_flag_reflects_the_saved_camera_frame(self):
        setup = profile_fixture()
        self.assertFalse(setup['crop_enabled'])
        moved = dict(setup['session_geometry'], roi=[20, 20, 340, 300])
        cropped = self.api().make_reference_setup(setup['profile'], setup['enabled'], moved,
                                                  setup['calibration_ranges'])
        self.assertTrue(cropped['crop_enabled'])
        with self.assertRaisesRegex(ValueError, 'crop'):
            self.api().make_reference_setup(setup['profile'], setup['enabled'],
                                            dict(moved, roi=[20, 20, 350, 300]), setup['calibration_ranges'])

    def test_physical_dimensions_must_be_finite_and_positive(self):
        with self.assertRaisesRegex(ValueError, 'dimensions'):
            self.api().build_assembly_profile(
                MarkerProfiles(), templates(), {'yellow': .016, 'red': .016},
                physical_assembly={'thin_plate_mm': [70, 60, -1], 'thick_plate_mm': [70, 60, 3]})

    def test_realigning_repeatedly_keeps_original_crop_and_template_geometry(self):
        api = self.api()
        original = profile_fixture()
        bounds = api.roi_to_reference((40, 22, 270, 250), (100, 160), (100, 40))
        for offset in range(10):
            yellow = (100 + offset, 160)
            red = (100 + offset, 40)
            crop = api.project_reference_roi(bounds, yellow, red, (360, 320))
            moved = api.make_reference_setup(original['profile'], original['enabled'],
                                             dict(yellow=yellow, red=red, roi=crop, roi_corners=bounds),
                                             original['calibration_ranges'])
            self.assertEqual(moved['session_geometry']['roi_corners'], bounds)
            self.assertEqual(moved['plate_ids'], original['plate_ids'])

    def test_unprepared_thick_plate_can_be_enabled_without_blocking_thin(self):
        api = self.api()
        from sensor_config import tracking_config
        from reference_tracking import detect_reference_markers
        from test_reference_tracking import assembly
        profile = api.build_assembly_profile(MarkerProfiles(), {'thin': templates()['thin']},
                                             {'yellow': .016, 'red': .016}, frame_size=(360, 320))
        base = profile_fixture()
        setup = api.make_reference_setup(profile, base['enabled'], base['session_geometry'],
                                         base['calibration_ranges'])
        result = detect_reference_markers(assembly(), tracking_config(setup))
        self.assertTrue(result.plates['thin'].valid)
        self.assertEqual(result.plates['thick'].status, 'template_required')

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('reference_config'),'assembly configuration missing')
        import reference_config
        return reference_config

    def test_alignment_changes_only_session_identity(self):
        api=self.api(); setup=profile_fixture()
        moved=deepcopy(setup['session_geometry']); moved['yellow'][0]+=2; moved['red'][0]+=2
        other=api.make_reference_setup(setup['profile'],setup['enabled'],moved,ranges=setup['calibration_ranges'])
        self.assertNotEqual(setup['setup_id'],other['setup_id'])
        self.assertEqual(setup['plate_ids'],other['plate_ids'])
        changed=deepcopy(setup['profile']);changed['roles']['blue']['close_gap']=1
        self.assertNotEqual(api.plate_calibration_id(changed,'thick'),setup['plate_ids']['thick'])
        self.assertEqual(api.plate_calibration_id(changed,'thin'),setup['plate_ids']['thin'])
        descriptive=deepcopy(setup['profile']);descriptive['plates']['thin']['marker_dimensions_mm']={'width':99,'height':77}
        self.assertEqual(api.plate_calibration_id(descriptive,'thin'),setup['plate_ids']['thin'])

    def test_json_enable_flags_and_placeholder_are_not_physical_identity(self):
        api=self.api();setup=profile_fixture()
        import json
        from sensor_config import load_setup,save_setup
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'setup.json';save_setup(path,setup)
            payload=json.loads(path.read_text());payload['enabled']['thick']=False
            path.write_text(json.dumps(payload));loaded=load_setup(path)
            self.assertFalse(loaded['enabled']['thick'])
            self.assertEqual(loaded['plate_ids'],setup['plate_ids'])
            from reference_config import compatible_zero_setup_ids
            self.assertIn(setup['setup_id'], compatible_zero_setup_ids(loaded, 'thin'))
            payload['enabled']['thin']=False;path.write_text(json.dumps(payload))
            with self.assertRaises(ValueError):load_setup(path)

    def test_roi_transform_and_overflow_and_required_crossover(self):
        api=self.api()
        corners=api.roi_to_reference((20,20,200,200),(100,160),(100,40))
        self.assertEqual(api.project_reference_roi(corners,(110,170),(110,50),(360,320)),(30,30,200,200))
        with self.assertRaises(ValueError):api.project_reference_roi(corners,(350,170),(350,50),(360,320))
        setup=profile_fixture()
        with self.assertRaises(ValueError):api.make_reference_setup(setup['profile'],setup['enabled'],setup['session_geometry'])

    def test_saved_setup_builds_runtime_profiles_as_colour_settings(self):
        from sensor_config import tracking_config
        from colour_processing import ColourSettings
        config=tracking_config(profile_fixture())
        self.assertIsInstance(config.profiles.roles['green'],ColourSettings)
        self.assertIsInstance(config.profiles.roles['yellow'],ColourSettings)
        self.assertEqual(set(config.templates),{'thin','thick'})
        self.assertEqual(profile_fixture()['controls'],{'ExposureTime':1000,'AnalogueGain':1.0,'ColourGains':(1.2,1.4)})


if __name__=='__main__':unittest.main()
