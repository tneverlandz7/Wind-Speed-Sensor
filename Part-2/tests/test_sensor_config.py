import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sensor_config import make_setup, save_setup, load_setup, tracking_config


def fixture_setup():
    return make_setup({'roi': [300, 50, 600, 850], 'pivot': [600, 100]},
                      {'ExposureTime': 1000, 'AnalogueGain': 1.0, 'ColourGains': [1.2, 1.4]})


class SetupTests(unittest.TestCase):
    def test_gap_closing_off_preserves_existing_setup_identity(self):
        setup = fixture_setup()
        # Captured from the valid pre-gap-filter setup; adding a disabled option
        # must not invalidate an existing calibration's fingerprint.
        self.assertEqual(setup['setup_id'], 'bce85099f126a3573d8dfcdec6b1de5ac147f483672a15a3bb7654c9f927f64e')
        off = make_setup(dict(setup['tracking'], close_gap=0), setup['controls'])
        self.assertEqual(off, setup)
        enabled = make_setup(dict(setup['tracking'], close_gap=1), setup['controls'])
        self.assertNotEqual(enabled['setup_id'], setup['setup_id'])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'setup.json'
            save_setup(path, enabled)
            self.assertEqual(tracking_config(load_setup(path)).close_gap, 1)

    def test_roundtrip_preserves_crop_and_identity(self):
        setup = fixture_setup()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'setup.json'
            save_setup(path, setup)
            loaded = load_setup(path)
        self.assertEqual(loaded, setup)
        self.assertEqual(tracking_config(loaded).roi, (300, 50, 600, 850))
        self.assertTrue(loaded['crop_enabled'])

    def test_geometry_and_control_changes_change_identity(self):
        setup = fixture_setup()
        changed = make_setup({'roi': [0, 0, 1332, 990], 'pivot': [600, 100]}, setup['controls'])
        self.assertFalse(changed['crop_enabled'])
        self.assertNotEqual(setup['setup_id'], changed['setup_id'])
        controls = dict(setup['controls'], ExposureTime=2000)
        self.assertNotEqual(make_setup(setup['tracking'], controls)['setup_id'], setup['setup_id'])

    def test_tampering_or_invalid_controls_cannot_load(self):
        setup = fixture_setup()
        setup['tracking']['roi'][0] = 350
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'setup.json'
            import json
            path.write_text(json.dumps(setup))
            with self.assertRaises(ValueError):
                load_setup(path)
        for value in (float('nan'), -1, 100000):
            with self.assertRaises(ValueError):
                make_setup(fixture_setup()['tracking'], {'ExposureTime': value, 'AnalogueGain': 1,
                                                        'ColourGains': [1, 1]})

    def test_roi_cannot_extend_outside_capture(self):
        with self.assertRaises(ValueError):
            make_setup({'roi': [1200, 0, 300, 990], 'pivot': [1250, 100]},
                       {'ExposureTime': 1000, 'AnalogueGain': 1, 'ColourGains': [1, 1]})


if __name__ == '__main__':
    unittest.main()
