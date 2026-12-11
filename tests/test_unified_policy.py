import json
from pathlib import Path
import runpy
import tempfile
import unittest

import numpy as np
import pandas as pd

from test_engine import chain,compiled,fake_rules
from prefab_engine.policy import Policy
from prefab_engine.solver import Solver
from prefab_engine.topology import Topology
from prefab_engine.validation import Validator


class UnifiedPolicyChecks(unittest.TestCase):
    def test_threshold_does_not_change_rule_applicability(self):
        for diameter in (25.,40.,50.,100.):
            with self.subTest(diameter=diameter):
                frame=chain(4);frame['公称直径']=diameter
                model,rules,policy=compiled(frame)
                self.assertEqual({r.rule for r in rules.requirements},{'S-F016'})
                self.assertFalse(rules.hard)
                solver=Solver(model,rules,policy).solve()
                self.assertEqual(int((~solver.state).sum()),1)
                self.assertFalse(solver.unresolved)
                self.assertFalse(any(r['rule'].startswith('S-F023') for r in solver.reason_ledger()))

    def test_valve_instrument_and_reinforcement_apply_to_every_diameter(self):
        for diameter in (25.,40.,50.,100.):
            for description,weld_type,rule in [('INSTRUMENT','bw','S-F007'),
                    ('VALVE','bw','S-F007'),('FLANGE','br','S-F008')]:
                with self.subTest(diameter=diameter,rule=rule,description=description):
                    frame=chain(1);frame['公称直径']=diameter
                    frame['描述1']=description;frame['焊接类型']=weld_type
                    _,rules,_=compiled(frame)
                    self.assertIn(rule,{c['rule'] for c in rules.hard[0]})

    def test_elbow_length_rules_apply_to_small_and_large_pipes(self):
        for diameter in (25.,40.,50.,100.):
            frame=chain(2);frame['公称直径']=diameter
            frame['材料唯一码1']=['P0','P1'];frame['描述1']='PIPE';frame['单位1']='米'
            frame['材料唯一码2']='E';frame['描述2']='ELBOW';frame['单位2']='个'
            frame['数量1']=3.
            _,rules,_=compiled(frame)
            req=next(r for r in rules.requirements if r.rule=='S-F017')
            self.assertEqual(req.choices,((1,),))
            frame['数量1']=12.
            _,rules,_=compiled(frame)
            for i in (0,1):self.assertIn('S-F012',{c['rule'] for c in rules.hard[i]})

    def near_plane(self):
        frame=chain(4)
        frame['焊点位置']=['0,0,0','1000,0,0','1000,1000,0','0,1000,1']
        model=Topology(frame)
        return model,fake_rules(model.n,[])

    def test_plane_tolerance_relaxes_the_same_component(self):
        model,rules=self.near_plane();state=np.ones(model.n,dtype=bool)
        self.assertTrue(any(v.rule=='S-F013' for v in Validator(model,rules,Policy()).all_violations(state)))
        self.assertFalse(Validator(model,rules,Policy(plane_tolerance_mm=5.)).all_violations(state))

    def test_plane_check_can_be_disabled(self):
        model,rules=self.near_plane();state=np.ones(model.n,dtype=bool)
        self.assertFalse(Validator(model,rules,Policy(plane_check_enabled=False)).all_violations(state))

    def test_plane_off_keeps_transport_length_and_missing_coordinate_protection(self):
        policy=Policy(plane_check_enabled=False)
        model=Topology(chain(3,step=8000.));v=Validator(model,fake_rules(model.n,[]),policy)
        self.assertTrue({'S-F018','S-F014'} <= {x.rule for x in v.all_violations(np.ones(model.n,dtype=bool))})
        frame=chain(3);frame.at[0,'焊点位置']=None
        model=Topology(frame);v=Validator(model,fake_rules(model.n,[]),policy)
        errors=v.geometry_violations({1})
        self.assertTrue(any(x.key.startswith('S-F018:data:') for x in errors))
        frame=chain(3,step=6000.);frame['公称直径']=25.
        model,rules,policy=compiled(frame,policy=policy)
        self.assertFalse(Solver(model,rules,policy).solve().state[1])

    def test_project_configuration_is_loaded_and_invalid_flags_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'project.json'
            path.write_text(json.dumps({'plane_check_enabled':False,'plane_tolerance_mm':5.}),encoding='utf-8')
            result=Policy.load(path)
            self.assertFalse(result.plane_check_enabled)
            self.assertEqual(result.plane_tolerance_mm,5.)
            for settings in ({'plane_check_enabled':'false'},{'plane_tolerance_mm':0},
                    {'plane_tolerance_mm':float('nan')},{'small_prefab':True}):
                path.write_text(json.dumps(settings),encoding='utf-8')
                with self.assertRaises(ValueError):Policy.load(path)

    def test_entry_uses_the_selected_project_policy(self):
        from test_source_input import HEADER, part
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory);source=folder/'input.pcf';config=folder/'project.json'
            source.write_text(HEADER+part('PIPE',1000,2000,'P')+part('FLANGE',2000,2100,'F')+
                              part('WELD',2000,2000,'W'),encoding='utf-8')
            config.write_text(json.dumps({'plane_check_enabled':False,'plane_tolerance_mm':5.}),encoding='utf-8')
            entry=Path(__file__).resolve().parents[1]/'预制率提高算法-重构版.py'
            if not entry.exists():entry=entry.with_name('algorithm.py')
            api=runpy.run_path(str(entry),run_name='project_policy_test')
            self.assertNotIn('run_legacy_table',api)
            api['run'](source,folder/'result',config,jobs=1)
            validation=next((folder/'result/units').glob('*/validation.json'))
            result=json.loads(validation.read_text(encoding='utf-8'))
            self.assertFalse(result['policy']['plane_check_enabled'])
            self.assertEqual(result['policy']['plane_tolerance_mm'],5.)


if __name__=='__main__':unittest.main()
