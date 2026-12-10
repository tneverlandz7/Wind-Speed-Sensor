import sys,tempfile
from pathlib import Path
import unittest
import json
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from plate_calibration import fit_plate_curve,save_bundle,load_bundle

class PlateCalibrationTests(unittest.TestCase):
    def test_thin_zero_counts_as_a_level_but_thick_zero_does_not(self):
        policy = dict(overall_min_mps=0, overall_max_mps=10, crossover_mps=4, boundary_owner='thin')
        points = self.points()
        thin = [p for p in points if p['plate'] == 'thin' and p['reference_speed_m_s'] != 3]
        thick = [p for p in points if p['plate'] == 'thick' and p['reference_speed_m_s'] != 7]
        self.assertEqual(fit_plate_curve('thin', thin, 10, policy).speeds, (0, 2, 4))
        with self.assertRaisesRegex(ValueError, 'three'):
            fit_plate_curve('thick', thick, 20, policy)

    def points(self):
        result=[]
        for plate,base,rows in [('thin',10,[(0,0),(2,4),(3,7),(4,9)]),('thick',20,[(5,3),(7,6),(9,10)])]:
            result.append(dict(plate=plate,role='calibration',reference_speed_m_s=0,mean_angle_deg=0,mean_raw_angle_deg=base,std_angle_deg=.1,valid_fraction=1))
            for speed,angle in rows:
                if speed==0:continue
                result.append(dict(plate=plate,role='calibration',reference_speed_m_s=speed,mean_angle_deg=angle,std_angle_deg=.1,valid_fraction=1))
            result.append(dict(plate=plate,role='validation',reference_speed_m_s=rows[-1][0],mean_angle_deg=rows[-1][1],std_angle_deg=.1,valid_fraction=1))
        return result
    def test_each_plate_gets_its_own_zero_and_no_fabricated_thick_origin(self):
        policy={'overall_min_mps':0,'overall_max_mps':10,'crossover_mps':4,'boundary_owner':'thin'}
        curves={p:fit_plate_curve(p,[r for r in self.points() if r['plate']==p],baseline=10 if p=='thin' else 20,ranges=policy) for p in ('thin','thick')}
        self.assertEqual(curves['thin'].predict(0),0)
        self.assertIsNone(curves['thick'].predict(0))
        self.assertAlmostEqual(curves['thick'].predict(6),7)
    def test_signed_negative_deflection_curve_is_supported(self):
        policy={'overall_min_mps':0,'overall_max_mps':10,'crossover_mps':4,'boundary_owner':'thin'}
        rows=[dict(role='calibration',reference_speed_m_s=0,mean_angle_deg=0,mean_raw_angle_deg=12,std_angle_deg=.1),
              *[dict(role='calibration',reference_speed_m_s=speed,mean_angle_deg=angle,std_angle_deg=.1)
                for speed,angle in [(1,-2),(2,-5),(3,-8)]],
              dict(plate='thin',role='validation',reference_speed_m_s=2.5,mean_angle_deg=-6.5)]
        curve=fit_plate_curve('thin',rows,12,policy)
        self.assertEqual(curve.predict(-5),2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'curve.json'
            setup = dict(setup_id='negative', plate_ids={'thin':'t','thick':'b'}, calibration_ranges=policy)
            save_bundle(path, dict(setup_id='negative', plate_ids=setup['plate_ids'],
                                   ranges=policy, curves={'thin': replace(curve, calibration_profile_id='t')}))
            self.assertEqual(load_bundle(path, setup)['curves']['thin'].predict(-5), 2)
    def test_bundle_roundtrip_and_range_mismatch_rejected(self):
        policy={'overall_min_mps':0,'overall_max_mps':10,'crossover_mps':4,'boundary_owner':'thin'}
        curves={p:replace(fit_plate_curve(p,[r for r in self.points() if r['plate']==p],10 if p=='thin' else 20,policy),calibration_profile_id='t' if p=='thin' else 'b') for p in ('thin','thick')}
        bundle={'version':2,'setup_id':'setup','plate_ids':{'thin':'t','thick':'b'},'ranges':policy,'curves':curves}
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'model.json';save_bundle(path,bundle)
            loaded=load_bundle(path,{'setup_id':'setup','plate_ids':bundle['plate_ids'],'calibration_ranges':policy})
            self.assertEqual(loaded['angle_convention'], 'shared_pivot_reference_v1')
            self.assertAlmostEqual(loaded['curves']['thick'].predict(6),7)
            moved={'setup_id':'different-alignment','plate_ids':bundle['plate_ids'],'calibration_ranges':policy}
            self.assertAlmostEqual(load_bundle(path,moved)['curves']['thin'].predict(5),7/3)
            wrong={'setup_id':'different-alignment','plate_ids':{'thin':'other','thick':'b'},'calibration_ranges':policy}
            with self.assertRaises(ValueError):load_bundle(path,wrong)
            with self.assertRaises(ValueError):load_bundle(path,{'setup_id':'setup','plate_ids':bundle['plate_ids'],'calibration_ranges':dict(policy,crossover_mps=5)})
            payload=json.loads(path.read_text());payload['curves']['thick']['speed_min']=0
            path.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError,'range|coverage'):
                load_bundle(path,{'setup_id':'setup','plate_ids':bundle['plate_ids'],'calibration_ranges':policy})

    def test_model_rejects_different_angle_convention(self):
        policy = dict(overall_min_mps=0, overall_max_mps=10, crossover_mps=4, boundary_owner='thin')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'calibration.json'
            path.write_text(json.dumps(dict(version=2, setup_id='setup', plate_ids={}, ranges=policy,
                                            angle_convention='image_vertical', curves={})))
            with self.assertRaisesRegex(ValueError, 'convention'):
                load_bundle(path, {'setup_id': 'setup', 'plate_ids': {}, 'calibration_ranges': policy})
if __name__=='__main__':unittest.main()
