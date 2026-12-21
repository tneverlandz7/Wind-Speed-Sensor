import importlib.util
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from wind.marker_profiles import MarkerProfiles
from test_reference_tracking import templates


def profile_fixture():
    from wind.assembly import build_assembly_profile, make_reference_setup
    profiles=MarkerProfiles(controls={'ExposureTime':1000,'AnalogueGain':1.,'ColourGains':(1.2,1.4)})
    profile=build_assembly_profile(profiles,templates(),{'yellow':.016,'red':.016},frame_size=(360,320))
    geometry={'yellow':[100,160],'red':[100,40],'roi':[0,0,360,320],'roi_corners':None}
    return make_reference_setup(profile, geometry)


class ConfigTests(unittest.TestCase):
    def test_crop_flag_reflects_the_saved_camera_frame(self):
        setup = profile_fixture()
        self.assertFalse(setup['crop_enabled'])
        moved = dict(setup['session_geometry'], roi=[20, 20, 340, 300])
        cropped = self.api().make_reference_setup(setup['profile'], moved)
        self.assertTrue(cropped['crop_enabled'])
        with self.assertRaisesRegex(ValueError, 'crop'):
            self.api().make_reference_setup(setup['profile'],
                                            dict(moved, roi=[20, 20, 350, 300]))

    def test_physical_dimensions_must_be_finite_and_positive(self):
        with self.assertRaisesRegex(ValueError, 'dimensions'):
            self.api().build_assembly_profile(
                MarkerProfiles(), templates(), {'yellow': .016, 'red': .016},
                physical_assembly={'thick_plate_mm': [70, 60, -1]})

    def test_realigning_repeatedly_keeps_original_crop_and_template_geometry(self):
        api = self.api()
        original = profile_fixture()
        bounds = api.roi_to_reference((40, 22, 270, 250), (100, 160), (100, 40))
        for offset in range(10):
            yellow = (100 + offset, 160)
            red = (100 + offset, 40)
            crop = api.project_reference_roi(bounds, yellow, red, (360, 320))
            moved = api.make_reference_setup(original['profile'],
                                             dict(yellow=yellow, red=red, roi=crop, roi_corners=bounds))
            self.assertEqual(moved['session_geometry']['roi_corners'], bounds)
            self.assertEqual(moved['plate_ids'], original['plate_ids'])

    def test_startup_projects_crop_from_original_geometry_after_roll_or_scale(self):
        api = self.api()
        base = profile_fixture()
        setup = api.make_reference_setup(base['profile'],
                                        dict(base['session_geometry'], roi=[80, 20, 160, 160], roi_corners=None))
        near = dict(yellow=(101, 160), red=(101, 40))
        self.assertIs(api.realign_reference_setup(setup, near), setup)
        rolled = api.realign_reference_setup(setup, dict(yellow=(160, 100), red=(280, 100)))
        self.assertEqual(rolled['session_geometry']['roi'], [140, 80, 160, 160])
        scaled = api.realign_reference_setup(rolled, dict(yellow=(120, 180), red=(120, 30)))
        self.assertEqual(scaled['session_geometry']['roi'], [95, 5, 200, 200])
        self.assertEqual(scaled['session_geometry']['roi_corners'], setup['session_geometry']['roi_corners'])
        with self.assertRaisesRegex(ValueError, 'outside'):
            api.realign_reference_setup(setup, dict(yellow=(250, 160), red=(250, 40)))

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('wind.assembly'),'assembly configuration missing')
        from wind import assembly as reference_config
        return reference_config

    def test_alignment_changes_only_session_identity(self):
        api=self.api(); setup=profile_fixture()
        moved=deepcopy(setup['session_geometry']); moved['yellow'][0]+=2; moved['red'][0]+=2
        other=api.make_reference_setup(setup['profile'],moved)
        self.assertNotEqual(setup['setup_id'],other['setup_id'])
        self.assertEqual(setup['plate_ids'],other['plate_ids'])
        changed=deepcopy(setup['profile']);changed['roles']['green']['close_gap']=1
        self.assertNotEqual(api.plate_calibration_id(changed,'thick'),setup['plate_ids']['thick'])
        descriptive=deepcopy(setup['profile']);descriptive['plates']['thick']['marker_dimensions_mm']={'width':99,'height':77}
        self.assertEqual(api.plate_calibration_id(descriptive,'thick'),setup['plate_ids']['thick'])

    def test_roi_transform_and_overflow(self):
        api=self.api()
        corners=api.roi_to_reference((20,20,200,200),(100,160),(100,40))
        self.assertEqual(api.project_reference_roi(corners,(110,170),(110,50),(360,320)),(30,30,200,200))
        with self.assertRaises(ValueError):api.project_reference_roi(corners,(350,170),(350,50),(360,320))

    def test_saved_setup_builds_runtime_profiles_as_colour_settings(self):
        from wind.sensor_config import tracking_config
        from wind.colour_processing import ColourSettings
        config=tracking_config(profile_fixture())
        self.assertIsInstance(config.profiles.roles['green'],ColourSettings)
        self.assertIsInstance(config.profiles.roles['yellow'],ColourSettings)
        self.assertEqual(set(config.templates),{'thick'})
        self.assertEqual(profile_fixture()['controls'],{'ExposureTime':1000,'AnalogueGain':1.0,'ColourGains':(1.2,1.4)})


if __name__=='__main__':unittest.main()
