import importlib.util
from pathlib import Path
import sys
import unittest
from dataclasses import replace

import cv2
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from marker_profiles import MarkerProfiles
from rectangular_marker import learn_marker_template


def assembly():
    frame=np.zeros((320,360,3),np.uint8)
    cv2.circle(frame,(100,160),9,(0,128,255),-1)
    cv2.circle(frame,(100,40),9,(0,0,255),-1)
    frame[150:171,200:241]=(0,255,0)
    frame[210:231,240:281]=(255,0,0)
    return frame


def templates():
    frame=assembly()
    return {key:learn_marker_template(cv2.inRange(frame,colour,colour),(100,160),(100,40))
            for key,colour in [('thin',(0,255,0)),('thick',(255,0,0))]}


class ReferenceTests(unittest.TestCase):
    def test_offset_crop_does_not_shift_fixed_reference_coordinates(self):
        api = self.api()
        config = api.ReferenceTrackingConfig(
            (70, 20, 240, 240), MarkerProfiles(), templates(), {'thin': True, 'thick': True},
            alignment={'yellow': (100, 160), 'red': (100, 40)},
        )
        result = api.detect_reference_markers(assembly(), config)
        self.assertEqual(result.references['yellow']['centre'], (100, 160))
        self.assertEqual(result.references['red']['centre'], (100, 40))
        self.assertTrue(result.plates['thin'].valid)

    def api(self):
        self.assertIsNotNone(importlib.util.find_spec('reference_tracking'),'shared detector missing')
        import reference_tracking
        return reference_tracking

    def test_independent_plate_loss_and_fixed_reference_failure(self):
        api=self.api()
        config=api.ReferenceTrackingConfig((0,0,360,320),MarkerProfiles(),templates(),{'thin':True,'thick':True})
        frame=assembly(); frame[210:231,240:281]=0
        observed=api.detect_reference_markers(frame,config)
        self.assertTrue(observed.plates['thin'].valid)
        self.assertFalse(observed.plates['thick'].valid)
        self.assertAlmostEqual(observed.plates['thin'].reference_angle_deg,-90)
        frame[25:55,85:115]=0
        observed=api.detect_reference_markers(frame,config)
        self.assertFalse(any(p.valid for p in observed.plates.values()))
        self.assertIn('red',observed.status)
        frame = assembly()
        frame[145:175, 85:115] = 0
        observed = api.detect_reference_markers(frame, config)
        self.assertFalse(any(p.valid for p in observed.plates.values()))
        self.assertIn('orange', observed.status)

    def test_disabled_role_ignored_and_saved_closing_applied(self):
        api=self.api()
        profiles=MarkerProfiles(); profiles.green=replace(profiles.green,close_gap=2)
        config=api.ReferenceTrackingConfig((0,0,360,320),profiles,templates(),{'thin':True,'thick':False})
        frame=assembly(); frame[150:171,219:221]=0
        original=frame.copy()
        observed=api.detect_reference_markers(frame,config)
        self.assertTrue(observed.plates['thin'].valid)
        self.assertNotEqual(observed.plates['thin'].fit.source,'partial')
        self.assertEqual(observed.plates['thick'].status,'disabled')
        self.assertEqual(observed.raw_masks['green'][160,220],0)
        self.assertEqual(observed.masks['green'][160,220],255)
        np.testing.assert_array_equal(frame,original)

    def test_fixed_marker_movement_and_duplicate_reference(self):
        api=self.api()
        config=api.ReferenceTrackingConfig((0,0,360,320),MarkerProfiles(),templates(),{'thin':True,'thick':True},
                                           alignment={'yellow':[100,160],'red':[100,40]})
        frame=assembly(); cv2.circle(frame,(320,40),9,(0,0,255),-1)
        self.assertIn('red',api.detect_reference_markers(frame,config).status)
        frame=assembly(); frame[25:55,85:115]=0; cv2.circle(frame,(104,40),9,(0,0,255),-1)
        self.assertIn('realign',api.detect_reference_markers(frame,config).status)

    def test_literal_reference_angle_and_wrap(self):
        api=self.api()
        self.assertEqual(api.reference_geometry((100,100),(100,200),(200,100))['reference_angle_deg'],90)
        self.assertEqual(api.reference_geometry((100,100),(100,200),(0,100))['reference_angle_deg'],-90)


if __name__=='__main__':unittest.main()
