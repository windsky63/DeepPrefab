import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import numpy as np
from test_engine import chain, fake_rules
from prefab_engine.policy import Policy
from prefab_engine.topology import Topology
from prefab_engine.validation import Validator


class SourceGeometryPolicyTests(unittest.TestCase):
    def model(self, missing_boundary=False):
        frame=chain(3)
        if missing_boundary:frame.loc[0,'焊点位置']=None
        context={'components':[dict(unit='U',id='P0',kind='pipe',length_m=1.,
            ports=[{'point':(13000.,3000.,0.)},{'point':(500.,0.,500.)}])]}
        return Topology(frame,context)

    def test_flag_controls_plane_and_transport_and_separates_cached_results(self):
        model=self.model();rules=fake_rules(3,[]);state=np.array([False,True,False])
        enabled=Validator(model,rules,Policy())
        disabled=Validator(model,rules,Policy(include_source_endpoints_in_geometry=False))
        self.assertEqual({v.rule for v in enabled.all_violations(state)},{'S-F013','S-F018'})
        self.assertFalse(disabled.all_violations(state))
        self.assertEqual({v.rule for v in enabled.all_violations(state)},{'S-F013','S-F018'})
        before=model.geometry({1});after=model.geometry({1},include_source_endpoints=False)
        self.assertEqual(after.full,(0,1,2))
        self.assertEqual(after.spans,(0.,0.,2000.))
        self.assertEqual(before.length,after.length)

    def test_disabling_source_points_does_not_remove_missing_weld_protection(self):
        model=self.model(missing_boundary=True)
        validator=Validator(model,fake_rules(3,[]),Policy(include_source_endpoints_in_geometry=False))
        errors=validator.all_violations(np.array([False,True,False]))
        self.assertTrue(any(v.key.startswith('S-F013:data:') for v in errors))

    def test_disabling_source_points_still_checks_weld_plane_and_transport(self):
        policy=Policy(include_source_endpoints_in_geometry=False)
        frame=chain(4)
        frame['焊点位置']=['0,0,0','1000,0,0','1000,1000,0','1000,1000,100']
        model=Topology(frame)
        errors=Validator(model,fake_rules(4,[]),policy).all_violations(np.ones(4,dtype=bool))
        self.assertIn('S-F013',{v.rule for v in errors})
        model=Topology(chain(3,step=8000.))
        errors=Validator(model,fake_rules(3,[]),policy).all_violations(np.array([False,True,False]))
        self.assertIn('S-F018',{v.rule for v in errors})

    def test_default_compatibility_and_boolean_configuration(self):
        with TemporaryDirectory() as directory:
            p=Path(directory)/'policy.json';p.write_text('{}',encoding='utf-8')
            self.assertTrue(Policy.load(p).include_source_endpoints_in_geometry)
            p.write_text(json.dumps({'include_source_endpoints_in_geometry':False}),encoding='utf-8')
            self.assertFalse(Policy.load(p).include_source_endpoints_in_geometry)
            for invalid in ('false',0,None):
                p.write_text(json.dumps({'include_source_endpoints_in_geometry':invalid}),encoding='utf-8')
                with self.assertRaises(ValueError):Policy.load(p)


if __name__=='__main__':unittest.main()
