import sys,tempfile
from pathlib import Path
import unittest
import json
import math
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from wind.plate_calibration import fit_plate_curve,save_bundle,load_bundle

class PlateCalibrationTests(unittest.TestCase):
    def test_zero_does_not_count_as_a_positive_level(self):
        policy = dict(overall_min_mps=0, overall_max_mps=10)
        points = self.points()
        thick = [p for p in points if p['plate'] == 'thick' and p['reference_speed_m_s'] != 7]
        with self.assertRaisesRegex(ValueError, 'three'):
            fit_plate_curve('thick', thick, 20, policy)

    def points(self):
        result=[]
        for plate,base,rows in [('thick',20,[(5,3),(7,6),(9,10)])]:
            result.append(dict(plate=plate,role='calibration',reference_speed_m_s=0,mean_angle_deg=0,mean_raw_angle_deg=base,std_angle_deg=.1,valid_fraction=1))
            for speed,angle in rows:
                if speed==0:continue
                result.append(dict(plate=plate,role='calibration',reference_speed_m_s=speed,mean_angle_deg=angle,std_angle_deg=.1,valid_fraction=1))
            result.append(dict(plate=plate,role='validation',reference_speed_m_s=rows[-1][0],mean_angle_deg=rows[-1][1],std_angle_deg=.1,valid_fraction=1))
        return result
    def test_zero_segment_and_measured_points_interpolate_in_squared_speed(self):
        policy={'overall_min_mps':0,'overall_max_mps':10}
        curve = fit_plate_curve('thick', self.points(), baseline=20, ranges=policy)
        self.assertEqual(curve.predict(0), 0)
        self.assertAlmostEqual(curve.predict(1.5), 5 / math.sqrt(2))
        self.assertIsNone(curve.predict(1.5, measured_only=True))
        self.assertAlmostEqual(curve.predict(4.5), math.sqrt(37))
        self.assertEqual(curve.predict(6), 7)
        self.assertAlmostEqual(curve.predict(11), math.sqrt(89))
        self.assertIsNone(curve.predict(11, measured_only=True))
        self.assertAlmostEqual(curve.predict(10 + 1e-9), 9.)
        self.assertIsNone(curve.predict(float('nan')))
    def test_signed_negative_deflection_curve_is_supported(self):
        policy={'overall_min_mps':0,'overall_max_mps':10}
        rows=[dict(role='calibration',reference_speed_m_s=0,mean_angle_deg=0,mean_raw_angle_deg=12,std_angle_deg=.1),
              *[dict(role='calibration',reference_speed_m_s=speed,mean_angle_deg=angle,std_angle_deg=.1)
                for speed,angle in [(1,-2),(2,-5),(3,-8)]],
              dict(plate='thick',role='validation',reference_speed_m_s=2.5,mean_angle_deg=-6.5)]
        curve=fit_plate_curve('thick',rows,12,policy)
        self.assertEqual(curve.predict(-5),2)
        self.assertAlmostEqual(curve.predict(-1), 1 / math.sqrt(2))
        self.assertAlmostEqual(curve.predict(-9), math.sqrt(9 + 5/3))
        self.assertIsNone(curve.predict(-9, measured_only=True))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'curve.json'
            setup = dict(setup_id='negative', plate_ids={'thick':'t'}, calibration_ranges=policy)
            save_bundle(path, dict(setup_id='negative', plate_ids=setup['plate_ids'],
                                   ranges=policy, curves={'thick': replace(curve, calibration_profile_id='t')}))
            self.assertEqual(load_bundle(path, setup)['curves']['thick'].predict(-5), 2)
    def test_bundle_roundtrip_and_range_mismatch_rejected(self):
        policy={'overall_min_mps':0,'overall_max_mps':10}
        curves={p:replace(fit_plate_curve(p,[r for r in self.points() if r['plate']==p],20,policy),calibration_profile_id='t') for p in ('thick',)}
        bundle={'version':3,'setup_id':'setup','plate_ids':{'thick':'t'},'ranges':policy,'curves':curves}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'model.json';save_bundle(path,bundle)
            loaded=load_bundle(path,{'setup_id':'setup','plate_ids':bundle['plate_ids'],'calibration_ranges':policy})
            self.assertEqual(loaded['angle_convention'], 'shared_pivot_reference_v1')
            self.assertAlmostEqual(loaded['curves']['thick'].predict(6),7)
            moved={'setup_id':'different-alignment','plate_ids':bundle['plate_ids'],'calibration_ranges':policy}
            self.assertAlmostEqual(load_bundle(path,moved)['curves']['thick'].predict(6),7)
            wrong={'setup_id':'different-alignment','plate_ids':{'thick':'other'},'calibration_ranges':policy}
            with self.assertRaises(ValueError):load_bundle(path,wrong)
            with self.assertRaises(ValueError):load_bundle(path,{'setup_id':'setup','plate_ids':bundle['plate_ids'],'calibration_ranges':dict(policy,overall_max_mps=9)})
            payload=json.loads(path.read_text());payload['curves']['thick']['speed_min']=0
            path.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError,'range|coverage'):
                load_bundle(path,{'setup_id':'setup','plate_ids':bundle['plate_ids'],'calibration_ranges':policy})

    def test_model_rejects_different_angle_convention(self):
        policy = dict(overall_min_mps=0, overall_max_mps=10)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'calibration.json'
            path.write_text(json.dumps(dict(version=3, setup_id='setup', plate_ids={}, ranges=policy,
                                            angle_convention='image_vertical', curves={})))
            with self.assertRaisesRegex(ValueError, 'convention'):
                load_bundle(path, {'setup_id': 'setup', 'plate_ids': {}, 'calibration_ranges': policy})
if __name__=='__main__':unittest.main()
