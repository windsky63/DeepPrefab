import sys
from pathlib import Path
import unittest
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import hashlib

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prefab_engine.domain import Requirement, DisjointSet
from prefab_engine.io import COLUMNS, run
from prefab_engine.policy import Policy
from prefab_engine.topology import Topology
from prefab_engine.rules import CompiledRules, REGISTRY, DISABLED
from prefab_engine.solver import Solver
from prefab_engine.validation import Validator
from prefab_engine.planning import Planner


def chain(n=5, step=1000., weights=None):
    rows = []
    for i in range(n):
        row = {column: None for column in COLUMNS}
        row.update(单元号='U', 管线号='L', 焊点编号=str(i), 公称直径=100., 英制=(weights[i] if weights else 4.),
            焊点类型='S', 焊接类型='bw', 焊接材料1='A', 焊接材料2='B', 焊点位置=f'{i*step},0,0',
            材料唯一码1=f'P{i-1}' if i else 'FL0', 材料唯一码2=f'P{i}' if i<n-1 else 'FL1',
            描述1='PIPE' if i else 'FLANGE', 描述2='PIPE' if i<n-1 else 'FLANGE',
            数量1=step/1000 if i else 1., 数量2=step/1000 if i<n-1 else 1.,
            单位1='米' if i else '个', 单位2='米' if i<n-1 else '个')
        rows.append(row)
    return pd.DataFrame(rows)


def compiled(frame, equipment=None, policy=None):
    model = Topology(frame)
    policy = policy or Policy()
    equipment = equipment or (pd.DataFrame(columns=['设备法兰口坐标']),
                              pd.DataFrame(columns=['管线号','设备位号','设备法兰口坐标']))
    return model, CompiledRules(model, policy, equipment), policy


def fake_rules(n, requirements, hard=None):
    return SimpleNamespace(requirements=requirements, hard=hard or {},
        alias=DisjointSet(n), aliases={i:(i,) for i in range(n)}, hints={}, warnings=[])


class RefactoredEngineChecks(unittest.TestCase):
    def test_ordinary_straight_run_needs_one_field_without_equipment(self):
        model, rules, policy = compiled(chain())
        self.assertFalse(rules.hard)
        solver = Solver(model,rules,policy).solve()
        self.assertEqual(int((~solver.state).sum()),1)
        self.assertEqual(len([r for r in rules.requirements if r.rule=='S-F016']),1)
        self.assertEqual(solver.status,'stable')
        self.assertFalse(solver.unresolved)

    def test_two_straights_over_eleven_metres_remains_fixed(self):
        model,rules,policy = compiled(chain(3,step=6000.))
        self.assertIn('S-F004',{c['rule'] for c in rules.hard[1]})
        solver = Solver(model,rules,policy).solve()
        self.assertFalse(solver.state[1])
        self.assertFalse(solver.unresolved)

    def test_small_pipe_joint_can_be_prefab_with_existing_adjacent_fields(self):
        for diameter in (25.,40.):
            with self.subTest(diameter=diameter):
                frame=chain(3);frame['公称直径']=diameter
                equipment=(pd.DataFrame({'设备法兰口坐标':['0,0,0','2000,0,0']}),
                           pd.DataFrame(columns=['管线号','设备位号','设备法兰口坐标']))
                model,rules,policy=compiled(frame,equipment)
                self.assertNotIn(1,rules.hard)
                state=np.array([False,True,False])
                self.assertFalse(Validator(model,rules,policy).all_violations(state))
                solver=Solver(model,rules,policy).solve()
                self.assertTrue(solver.state[1])
                self.assertFalse(solver.unresolved)

    def test_small_pipe_joints_still_respect_transport_and_length_evidence(self):
        for diameter in (25.,40.):
            for step in (5500.,6000.):
                with self.subTest(diameter=diameter,step=step):
                    frame=chain(3,step=step);frame['公称直径']=diameter
                    _,rules,_=compiled(frame)
                    self.assertEqual(1 in rules.hard,step>5500.)
                    if step>5500.:
                        self.assertIn('S-F004',{c['rule'] for c in rules.hard[1]})
            frame=chain(1);frame['公称直径']=diameter
            frame['描述1']='PIPE';frame['描述2']='PIPE'
            frame['单位1']='个';frame['单位2']='个'
            _,rules,_=compiled(frame)
            self.assertIn('S-F004',{c['rule'] for c in rules.hard[0]})

    def test_small_pipe_restoration_does_not_override_equipment_or_split_requirements(self):
        frame=chain(3);frame['公称直径']=25.
        _,rules,_=compiled(frame)
        self.assertFalse(any(r.rule=='S-F023' for r in rules.requirements))
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},
                         {(0,1,2)})
        equipment=(pd.DataFrame({'设备法兰口坐标':['1000,0,0']}),
                   pd.DataFrame(columns=['管线号','设备位号','设备法兰口坐标']))
        model,rules,policy=compiled(frame,equipment)
        self.assertIn('S-F010',{c['rule'] for c in rules.hard[1]})
        solver=Solver(model,rules,policy).solve()
        self.assertFalse(solver.state[1])
        self.assertFalse(solver.unresolved)

    def test_ordinary_run_reuses_an_existing_end_field(self):
        model,rules,policy=compiled(chain())
        req=next(r for r in rules.requirements if r.rule=='S-F016')
        state=np.ones(5,dtype=bool)
        self.assertIsNotNone(req.evaluate(state))
        state[0]=False
        self.assertIsNone(req.evaluate(state))
        rules.hard[0]=[dict(rule='S-F010',reason='fixed interface')]
        solver=Solver(model,rules,policy).solve()
        self.assertEqual(np.flatnonzero(~solver.state).tolist(),[0])

    def test_disconnected_straight_runs_do_not_share_adjustment_cut(self):
        first=chain(3);second=chain(3)
        second['材料唯一码1']=second['材料唯一码1']+'-other'
        second['材料唯一码2']=second['材料唯一码2']+'-other'
        model,rules,policy=compiled(pd.concat([first,second],ignore_index=True))
        reqs=[r for r in rules.requirements if r.rule=='S-F016']
        self.assertEqual({r.watch for r in reqs},{(0,1,2),(3,4,5)})
        state=Solver(model,rules,policy).solve().state
        self.assertEqual(int((~state[:3]).sum()),1)
        self.assertEqual(int((~state[3:]).sum()),1)

    def test_ordinary_run_stops_at_elbow(self):
        frame=chain(5)
        frame.loc[1,'描述2']='ELBOW';frame.loc[2,'描述1']='ELBOW'
        frame.loc[1,'单位2']='个';frame.loc[2,'单位1']='个'
        _,rules,_=compiled(frame)
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},
                         {(0,1),(2,3,4)})

    def two_tees_frame(self):
        frame=chain(10)
        frame['材料唯一码1']=['F0','P0','T0','P1','T1','P2','T0','T1','PB0','PB1']
        frame['材料唯一码2']=['P0','T0','P1','T1','P2','F1','PB0','PB1','FB0','FB1']
        for side in (1,2):
            frame[f'描述{side}']=[('TEE' if code.startswith('T') else 'FLANGE' if code.startswith('F') else 'PIPE') for code in frame[f'材料唯一码{side}']]
            frame[f'单位{side}']=['米' if desc=='PIPE' else '个' for desc in frame[f'描述{side}']]
        frame['焊点位置']=['0,0,0','1000,0,0','1200,0,0','2200,0,0','2400,0,0','3400,0,0',
                           '1100,100,0','2300,100,0','1100,1000,0','2300,1000,0']
        return frame

    def test_main_run_passes_multiple_tees_and_keeps_branches_separate(self):
        _,rules,_=compiled(self.two_tees_frame())
        groups={r.watch for r in rules.requirements if r.rule=='S-F016'}
        self.assertEqual(groups,{(0,1,2,3,4,5),(6,8),(7,9)})

    def test_branch_fields_do_not_replace_main_field_through_tees(self):
        model,rules,policy=compiled(self.two_tees_frame())
        req=next(r for r in rules.requirements if r.rule=='S-F016' and 0 in r.watch)
        state=np.ones(10,dtype=bool);state[[6,7]]=False
        self.assertIsNotNone(req.evaluate(state))
        state[4]=False
        self.assertIsNone(req.evaluate(state))
        solver=Solver(model,rules,policy).solve()
        self.assertEqual(int((~solver.state[:6]).sum()),1)

    def test_tee_main_group_does_not_depend_on_spreadsheet_order(self):
        frame=self.two_tees_frame().iloc[[6,0,8,3,2,9,1,7,5,4]].reset_index(drop=True)
        _,rules,_=compiled(frame)
        groups={frozenset(frame.at[i,'焊点编号'] for i in r.watch) for r in rules.requirements if r.rule=='S-F016'}
        self.assertEqual(groups,{frozenset(map(str,range(6))),frozenset(('6','8')),frozenset(('7','9'))})

    def partial_tee_frame(self):
        frame=chain(4)
        frame.at[1,'描述2']='TEE';frame.at[2,'描述1']='TEE'
        frame.at[1,'单位2']='个';frame.at[2,'单位1']='个'
        frame['焊点位置']=['0,0,0','1000,0,0','1200,0,0','2200,0,0']
        return frame

    def reducer_frame(self,description='ECCENTRIC REDUCER',offset=20.):
        frame=chain(4)
        frame.at[1,'描述2']=description;frame.at[2,'描述1']=description
        frame.at[1,'单位2']='个';frame.at[2,'单位1']='个'
        frame.at[1,'数量2']=1.;frame.at[2,'数量1']=1.
        frame['公称直径']=[80.,80.,100.,100.]
        frame['焊点位置']=['0,0,0','1000,0,0',f'1100,{offset},0',f'2100,{offset},0']
        return frame

    def test_eccentric_reducer_uses_pipe_axes_and_shares_small_end_field(self):
        model,rules,policy=compiled(self.reducer_frame())
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1,2,3)})
        self.assertIn('S-F011',{c['rule'] for c in rules.hard[1]})
        solver=Solver(model,rules,policy).solve()
        self.assertEqual(np.flatnonzero(~solver.state).tolist(),[1])

    def test_concentric_and_generic_reducers_continue_aligned_pipe_run(self):
        for description in ('CONCENTRIC REDUCER','REDUCER'):
            with self.subTest(description=description):
                _,rules,_=compiled(self.reducer_frame(description,offset=0.))
                self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1,2,3)})

    def test_reducer_does_not_join_different_pipe_directions(self):
        frame=self.reducer_frame();frame.at[3,'焊点位置']='1100,1020,0'
        _,rules,_=compiled(frame)
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1),(2,3)})
        self.assertTrue(any(w['kind']=='adjustment_reducer_axis_mismatch' for w in rules.warnings))

    def test_reducer_with_one_pipe_axis_can_continue_and_records_fallback(self):
        frame=self.reducer_frame();frame.at[3,'材料唯一码1']='DISCONNECTED'
        _,rules,_=compiled(frame)
        self.assertTrue(any(1 in r.watch and 2 in r.watch for r in rules.requirements if r.rule=='S-F016'))
        self.assertTrue(any(w['kind']=='adjustment_reducer_axis_fallback' and w['basis']=='one_pipe_axis' for w in rules.warnings))

    def short_tee_flange_frame(self):
        frame=chain(5)
        frame['材料唯一码1']=['F0','P0','T','T','PB']
        frame['材料唯一码2']=['P0','T','P1','PB','FB']
        for side in (1,2):
            frame[f'描述{side}']=['TEE' if c=='T' else 'PIPE' if c.startswith('P') else 'FLANGE' for c in frame[f'材料唯一码{side}']]
            frame[f'单位{side}']=['米' if c.startswith('P') else '个' for c in frame[f'材料唯一码{side}']]
        frame['焊点位置']=['-1000,0,0','-100,0,0','100,0,0','0,50,0','0,200,0']
        frame.at[3,'数量2']=.15;frame.at[4,'数量1']=.15
        return frame

    def test_short_tee_pipe_flange_exception_does_not_get_adjustment_cut(self):
        model,rules,policy=compiled(self.short_tee_flange_frame())
        self.assertEqual(rules.adjustment_exempt,{3,4})
        self.assertFalse(any(set(r.watch)<={3,4} for r in rules.requirements if r.rule=='S-F016'))
        solver=Solver(model,rules,policy).solve()
        self.assertTrue(solver.state[3]);self.assertTrue(solver.state[4])

    def test_short_tee_exception_does_not_override_other_field_requirement(self):
        frame=self.short_tee_flange_frame();frame.at[4,'描述2']='FLANGE NPT'
        model,rules,policy=compiled(frame)
        self.assertEqual(rules.adjustment_exempt,{3,4})
        self.assertFalse(Solver(model,rules,policy).solve().state[4])

    def test_adjustment_exception_uses_construction_facts_not_display_labels(self):
        frame=chain(3);frame['规则']='S-F003'
        _,rules,_=compiled(frame)
        self.assertFalse(rules.adjustment_exempt)
        self.assertTrue(any(r.rule=='S-F016' for r in rules.requirements))

    def test_vertical_adjustment_prefers_original_height_over_lower_inches(self):
        frame=chain(4,weights=[1.,1.,20.,1.])
        frame['焊点位置']=['0,0,100','0,0,1200','0,0,1350','0,0,2300']
        model,rules,policy=compiled(frame)
        req=next(r for r in rules.requirements if r.rule=='S-F016')
        self.assertEqual(req.choices,((2,),))
        self.assertEqual(np.flatnonzero(~Solver(model,rules,policy).solve().state).tolist(),[2])

    def test_horizontal_adjustment_prefers_original_coordinate_order(self):
        frame=chain(3,weights=[1.,1.,20.]);frame['焊点位置']=['2000,0,0','1000,0,0','0,0,0']
        model,rules,policy=compiled(frame)
        self.assertEqual(next(r for r in rules.requirements if r.rule=='S-F016').choices,((2,),))
        self.assertEqual(np.flatnonzero(~Solver(model,rules,policy).solve().state).tolist(),[2])

    def test_fitting_only_run_can_use_reducer_endpoint_axis_and_candidate(self):
        frame=chain(2)
        frame['材料唯一码1']=['F0','R'];frame['材料唯一码2']=['R','F1']
        frame['描述1']=['FLANGE','CONCENTRIC REDUCER'];frame['描述2']=['CONCENTRIC REDUCER','FLANGE']
        frame['单位1']='个';frame['单位2']='个'
        _,rules,_=compiled(frame)
        self.assertEqual(next(r for r in rules.requirements if r.rule=='S-F016').choices,((0,),))
        self.assertTrue(any(w['kind']=='adjustment_reducer_axis_fallback' and w['basis']=='fitting_end_coordinates' for w in rules.warnings))

    def test_reducer_run_is_independent_of_source_row_order_and_axis_sign(self):
        frame=self.reducer_frame().iloc[[3,1,0,2]].reset_index(drop=True)
        _,rules,_=compiled(frame)
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1,2,3)})

    def test_consecutive_reducers_find_real_pipes_beyond_inline_materials(self):
        frame=chain(5)
        frame['材料唯一码1']=['F0','P0','R0','R1','P1']
        frame['材料唯一码2']=['P0','R0','R1','P1','F1']
        for side in (1,2):
            frame[f'描述{side}']=['ECCENTRIC REDUCER' if c.startswith('R') else 'PIPE' if c.startswith('P') else 'FLANGE' for c in frame[f'材料唯一码{side}']]
            frame[f'单位{side}']=['米' if c.startswith('P') else '个' for c in frame[f'材料唯一码{side}']]
        frame['焊点位置']=['0,0,0','1000,0,0','1100,10,0','1200,20,0','2200,20,0']
        _,rules,_=compiled(frame)
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1,2,3,4)})

    def test_reducer_offset_does_not_fragment_straight_run_through_tee(self):
        frame=chain(6)
        frame.loc[1,['描述2','单位2']]=['TEE','个'];frame.loc[2,['描述1','单位1']]=['TEE','个']
        frame.loc[3,['描述2','单位2']]=['ECCENTRIC REDUCER','个']
        frame.loc[4,['描述1','单位1']]=['ECCENTRIC REDUCER','个']
        frame['焊点位置']=['0,0,0','1000,0,0','1200,0,0','2200,0,0','2300,20,0','3300,20,0']
        _,rules,_=compiled(frame)
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1,2,3,4,5)})

    def test_single_weld_3d_fitting_bundle_still_requires_coplanarity(self):
        frame=chain(4)
        frame['材料唯一码1']=['F0','R','T','T'];frame['材料唯一码2']=['R','T','F1','F2']
        frame['描述1']=['FLANGE','ECCENTRIC REDUCER','TEE','TEE']
        frame['描述2']=['ECCENTRIC REDUCER','TEE','FLANGE','FLANGE']
        frame['焊点位置']=['0,0,100','100,0,0','200,0,0','100,100,0']
        model=Topology(frame);validator=Validator(model,fake_rules(4,[]),Policy())
        state=np.array([False,True,False,False])
        self.assertIn('S-F013',{v.rule for v in validator.check_change(state,[1])})

    def test_two_port_tee_passes_run_when_both_adjacent_axes_confirm(self):
        _,rules,_=compiled(self.partial_tee_frame())
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1,2,3)})

    def test_two_port_tee_does_not_join_a_turning_branch(self):
        frame=self.partial_tee_frame()
        frame.at[2,'焊点位置']='1200,200,0';frame.at[3,'焊点位置']='1200,1200,0'
        _,rules,_=compiled(frame)
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},{(0,1),(2,3)})
        self.assertTrue(any(w['kind']=='adjustment_tee_main_unconfirmed' for w in rules.warnings))

    def test_two_port_tee_does_not_guess_without_external_axis(self):
        frame=self.partial_tee_frame();frame.at[3,'材料唯一码1']='DISCONNECTED'
        _,rules,_=compiled(frame)
        self.assertFalse(any(1 in r.watch and 2 in r.watch for r in rules.requirements if r.rule=='S-F016'))
        self.assertTrue(any(w['kind']=='adjustment_tee_main_unconfirmed' for w in rules.warnings))

    def test_branch_outlet_field_does_not_satisfy_parent_adjustment(self):
        frame=chain(4)
        frame['公称直径']=[200.,200.,100.,100.]
        frame['材料唯一码1']=['F0','P','P','O'];frame['材料唯一码2']=['P','F1','O','PB']
        frame['描述1']=['FLANGE','PIPE','PIPE','WELDOLET'];frame['描述2']=['PIPE','FLANGE','WELDOLET','PIPE']
        frame['单位1']=['个','米','米','个'];frame['单位2']=['米','个','个','米']
        _,rules,_=compiled(frame)
        req=next(r for r in rules.requirements if r.rule=='S-F016' and r.watch==(0,1))
        self.assertIsNotNone(req.evaluate(np.array([True,True,False,False])))

    def elbow_frame(self,lengths):
        frame=chain(2)
        frame.loc[0,['材料唯一码1','材料唯一码2','描述1','描述2','数量1','数量2','单位1','单位2']]=['P0','E','PIPE','ELBOW',lengths[0],1.,'米','个']
        frame.loc[1,['材料唯一码1','材料唯一码2','描述1','描述2','数量1','数量2','单位1','单位2']]=['E','P1','ELBOW','PIPE',1.,lengths[1],'个','米']
        return frame

    def test_sf017_sequential_short_side_and_equal_second_side(self):
        for lengths,expected in [((3.,4.),0),((4.,3.),1),((3.,3.),1)]:
            with self.subTest(lengths=lengths):
                _,rules,_=compiled(self.elbow_frame(lengths))
                req=next(r for r in rules.requirements if r.rule=='S-F017')
                self.assertEqual(req.evaluate(np.array([True,True])).repairs,((expected,),))
                # Original trigger is both ends S; a field on the other side suffices.
                state=np.ones(2,dtype=bool);state[1-expected]=False
                self.assertIsNone(req.evaluate(state))

    def test_sf003_sequential_whole_pipe_side_and_elevation_ties(self):
        for lengths,zs,expected in [((6.,12.),(0,0),1),((12.,6.),(0,0),0),
                                    ((6.,6.),(100,0),1),((6.,6.),(0,0),0)]:
            with self.subTest(lengths=lengths,zs=zs):
                frame=chain(3)
                frame['焊点位置']=[f'0,0,{zs[0]}',f'1000,0,{zs[1]}','500,100,0']
                frame['材料唯一码1']=['P0','P1','PB'];frame['材料唯一码2']='T'
                frame['描述1']='PIPE';frame['描述2']='TEE'
                frame['数量1']=[*lengths,1.];frame['数量2']=1.
                frame['单位1']='米';frame['单位2']='个'
                _,rules,_=compiled(frame)
                req=next(r for r in rules.requirements if r.rule=='S-F003')
                self.assertEqual(req.evaluate(np.ones(3,dtype=bool)).repairs,((expected,),))
                state=np.ones(3,dtype=bool);state[1-expected]=False
                self.assertIsNone(req.evaluate(state))

    def test_sf025_sequential_selected_elbow_pair_is_fixed(self):
        for elevations,expected in [((100.,0.),(2,3)),((0.,100.),(0,1)),((0.,0.),(0,1))]:
            with self.subTest(elevations=elevations):
                frame=chain(4)
                frame['材料唯一码1']=['P0','E1','MID','E2']
                frame['材料唯一码2']=['E1','MID','E2','P1']
                frame['描述1']=['PIPE','ELBOW','PIPE','ELBOW']
                frame['描述2']=['ELBOW','PIPE','ELBOW','PIPE']
                frame['单位1']=['米','个','米','个'];frame['单位2']=['个','米','个','米']
                frame['焊点位置']=[f'0,0,{elevations[0]}','100,0,0',
                                     f'1100,500,{elevations[1]}',f'1200,500,{elevations[1]}']
                # Central pipe is horizontal within the original 50mm tolerance.
                if elevations[1]>50:
                    frame.at[1,'焊点位置']=f'100,0,{elevations[1]}'
                _,rules,_=compiled(frame)
                req=next(r for r in rules.requirements if r.rule=='S-F025')
                self.assertEqual(req.choices,(expected,))
                state=np.ones(4,dtype=bool)
                for i in set(range(4))-set(expected): state[i]=False
                self.assertIsNotNone(req.evaluate(state))

    def test_exactly_eleven_metres_does_not_trigger_pair_constraint(self):
        model,rules,policy = compiled(chain(3,step=5500.))
        self.assertNotIn(1,rules.hard)
        self.assertFalse(any(c['rule']=='S-F004' for cs in rules.hard.values() for c in cs))
        self.assertFalse(Solver(model,rules,policy).solve().unresolved)

    def test_slope_preserves_both_actual_pipe_ends(self):
        frame=chain(3)
        frame.at[1,'焊点位置']='1000,100,100'
        _,rules,_=compiled(frame)
        self.assertIn('S-F006',{c['rule'] for c in rules.hard[0]})
        self.assertIn('S-F006',{c['rule'] for c in rules.hard[1]})

    def test_multiple_active_reasons_are_not_overwritten(self):
        frame=chain(3,step=6000.)
        frame.at[1,'焊点位置']='6000,100,100'
        model,rules,policy=compiled(frame)
        self.assertTrue({'S-F004','S-F006'}.issubset({c['rule'] for c in rules.hard[1]}))
        ledger=Solver(model,rules,policy).solve().reason_ledger()
        self.assertTrue({'S-F004','S-F006'}.issubset({c['rule'] for c in ledger if c['index']==1}))

    def test_boundary_and_single_core_are_checked_for_size(self):
        frame=chain(3,step=6000.)
        model=Topology(frame)
        validator=Validator(model,fake_rules(3,[]),Policy())
        state=np.array([False,True,False])
        self.assertIn('S-F018',{v.rule for v in validator.check_region(state,0)})
        self.assertEqual(model.geometry({1}).spans[-1],12000.)

    def test_inclined_plane_is_accepted_and_3d_boundary_is_not(self):
        frame=chain(5)
        points=[(0,0,0),(1000,0,1000),(1000,1000,2000),(2000,1000,3000),(2000,2000,4000)]
        frame['焊点位置']=[','.join(map(str,p)) for p in points]
        model=Topology(frame)
        self.assertLess(model.geometry({1,2,3}).plane_error,.1)
        frame.at[0,'焊点位置']='0,0,1000'
        model=Topology(frame)
        self.assertGreater(model.geometry({1,2,3}).plane_error,.1)

    def test_material_codes_do_not_connect_different_units(self):
        first=chain(3); second=first.copy();second['单元号']='OTHER'
        model=Topology(pd.concat([first,second],ignore_index=True))
        self.assertEqual(len(model.components(np.ones(6,dtype=bool),range(6))),2)

    def test_shared_requirements_can_use_the_same_field_cut(self):
        model=Topology(chain(3))
        requirements=[Requirement('a','S-F016','adjustment',(0,1,2),((1,),),'adjust'),
                      Requirement('b','S-F031','adjustment',(0,1,2),((1,),),'device adjust')]
        rules=fake_rules(3,requirements)
        solver=Solver(model,rules,Policy()).solve()
        self.assertEqual(np.flatnonzero(~solver.state).tolist(),[1])
        causes={x['rule'] for x in solver.reason_ledger() if x['index']==1}
        self.assertTrue({'S-F016','S-F031'}.issubset(causes))

    def test_rule_failure_does_not_mutate_the_proposed_state(self):
        model=Topology(chain(3))
        req=Requirement('a','S-F017','local',(0,1,2),((1,),),'field required')
        validator=Validator(model,fake_rules(3,[req]),Policy())
        trial=np.ones(3,dtype=bool);before=trial.copy()
        self.assertTrue(validator.check_change(trial,[1]))
        np.testing.assert_array_equal(trial,before)

    def swap_setup(self,new_weight,branch_weight):
        model=Topology(chain(5,weights=[1,10,new_weight,1,branch_weight]))
        requirements=[Requirement('cut','S-F018','component',(1,2),((1,),(2,)),'at least one field'),
            Requirement('branch','S-F022','local',(2,3,4),((4,),),'branch needs field',
                        kind='outlet',ends=(4,),external=(2,3))]
        rules=fake_rules(5,requirements,hard={3:[dict(rule='S-F010',reason='device')]})
        state=np.array([True,False,True,False,True])
        validator=Validator(model,rules,Policy())
        self.assertFalse(validator.all_violations(state))
        return Planner(validator),state

    def test_swap_counts_later_branch_loss_and_rejects_worse_plan(self):
        planner,state=self.swap_setup(9,5)
        after=planner.optimize_region(state,0)
        np.testing.assert_array_equal(after,state)

    def test_swap_commits_all_related_changes_only_when_final_cost_improves(self):
        planner,state=self.swap_setup(3,2)
        after=planner.optimize_region(state,0)
        self.assertTrue(after[1]);self.assertFalse(after[2]);self.assertFalse(after[4])
        self.assertFalse(planner.validator.all_violations(after))
        self.assertLess(planner.validator.objective(after,0),planner.validator.objective(state,0))

    def test_unrepairable_requirement_is_conflict_not_success(self):
        model=Topology(chain(2))
        requirement=Requirement('impossible','S-F016','adjustment',(0,1),(),'no adjustable weld')
        solver=Solver(model,fake_rules(2,[requirement]),Policy()).solve()
        self.assertEqual(solver.status,'conflict')
        self.assertFalse(solver.verification()['implemented_constraints_passed'])

    def test_all_diameters_use_connected_runs_not_small_alternating_pairs(self):
        frame=chain(4);frame['公称直径']=25.
        frame=frame.iloc[[0,2,1,3]].reset_index(drop=True)
        model,rules,policy=compiled(frame)
        self.assertFalse(any(r.rule=='S-F023' for r in rules.requirements))
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},
                         {(0,1,2,3)})
        self.assertEqual(int((~Solver(model,rules,policy).solve().state).sum()),1)

    def small_tee_frame(self):
        frame=chain(3);frame['公称直径']=25.
        frame['材料唯一码1']='T';frame['材料唯一码2']=['F0','F1','F2']
        frame['描述1']='TEE';frame['描述2']='FLANGE'
        frame['单位1']='个';frame['单位2']='个';frame['数量1']=1.;frame['数量2']=1.
        frame['焊点位置']=['-100,0,0','100,0,0','0,100,0']
        return frame

    def test_small_tee_does_not_create_all_pairs_field_requirements(self):
        model,rules,policy=compiled(self.small_tee_frame())
        self.assertFalse(any(r.rule=='S-F023' for r in rules.requirements))
        self.assertIn('S-F003',{c['rule'] for c in rules.hard[2]})
        solver=Solver(model,rules,policy).solve()
        self.assertFalse(solver.unresolved)
        self.assertEqual(int((~solver.state).sum()),2)  # Branch + shared main-run adjustment.

    def test_small_tee_can_share_one_existing_field_without_extra_cut(self):
        frame=self.small_tee_frame();frame.at[1,'描述2']='VALVE'
        model,rules,policy=compiled(frame)
        solver=Solver(model,rules,policy).solve()
        self.assertEqual(np.flatnonzero(~solver.state).tolist(),[1,2])
        self.assertIn('S-F007',{c['rule'] for c in rules.hard[1]})

    def test_tee_pipe_arms_use_unified_adjustment_groups(self):
        frame=chain(6);frame['公称直径']=25.
        frame['材料唯一码1']=['T','T','T','P0','P1','P2']
        frame['材料唯一码2']=['P0','P1','P2','F0','F1','F2']
        frame['描述1']=['TEE']*3+['PIPE']*3;frame['描述2']=['PIPE']*3+['FLANGE']*3
        frame['单位1']=['个']*3+['米']*3;frame['单位2']=['米']*3+['个']*3
        frame['焊点位置']=['-100,0,0','100,0,0','0,100,0','-1100,0,0','1100,0,0','0,1100,0']
        _,rules,_=compiled(frame)
        self.assertFalse(any(r.rule=='S-F023' for r in rules.requirements))
        self.assertEqual({r.watch for r in rules.requirements if r.rule=='S-F016'},
                         {(0,1,3,4),(2,5)})

    def test_interface_paths_share_one_real_adjustment_cut(self):
        frame=chain(5,weights=[4,10,1,10,4])
        install=pd.DataFrame({'设备法兰口坐标':['0,0,0','4000,0,0']})
        devices=pd.DataFrame({'管线号':['L','L'],'设备位号':['E','E'],
                              '设备法兰口坐标':['0,0,0','4000,0,0']})
        model,rules,policy=compiled(frame,(install,devices))
        solver=Solver(model,rules,policy).solve()
        self.assertEqual(np.flatnonzero(~solver.state).tolist(),[0,2,4])
        self.assertFalse(solver.unresolved)
        causes={r['rule'] for r in solver.reason_ledger() if r['index']==2}
        self.assertIn('S-F031',causes)
        self.assertNotIn('S-F016',causes)  # Existing interface F already adjusts this straight run.

    def test_jacket_pairs_are_atomic_and_one_to_one(self):
        inner=chain(3)
        outer=inner.copy();outer['管线号']='L(OUT)'
        outer['材料唯一码1']=outer['材料唯一码1']+'-OUT'
        outer['材料唯一码2']=outer['材料唯一码2']+'-OUT'
        outer['焊点位置']=[f'{i*1000},10,0' for i in range(3)]
        inner.at[1,'描述1']='PIPE PVC'
        model,rules,policy=compiled(pd.concat([inner,outer],ignore_index=True))
        self.assertEqual(set(rules.alias.groups()),{(0,3),(1,4),(2,5)})
        solver=Solver(model,rules,policy).solve()
        self.assertFalse(solver.state[1]);self.assertFalse(solver.state[4])
        self.assertFalse(solver.unresolved)

    def test_missing_boundary_coordinates_are_not_silently_certified(self):
        frame=chain(3);frame.at[1,'焊点位置']=None
        model,rules,policy=compiled(frame)
        solver=Solver(model,rules,policy).solve()
        self.assertFalse(solver.state.any())
        self.assertTrue(solver.verification()['input_quality_warnings'])
        self.assertTrue(pd.isna(model.frame.at[1,'焊点位置']))

    def test_io_preserves_input_and_emits_readable_empty_audits(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp);source=folder/'input.xlsx';output=folder/'out'
            chain().to_excel(source,index=False)
            before=hashlib.sha256(source.read_bytes()).hexdigest()
            result=run(source,None,output)
            self.assertTrue(result['implemented_constraints_passed'])
            self.assertEqual(before,hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(pd.read_excel(output/'result-运行后.xlsx').shape,(5,34))
            self.assertIn('before',pd.read_csv(output/'state_changes.csv').columns)
            self.assertIn('before_inches',pd.read_csv(output/'cut_replacements.csv').columns)

    def test_every_current_rule_has_explicit_registration(self):
        expected={'S-F000','S-F002','S-F003','S-F004','S-F005','S-F006','S-F007',
            'S-F008','S-F009','S-F010','S-F010-2','S-F011','S-F012','S-F013','S-F014','S-F015',
            'S-F016','S-F017','S-F018','S-F019','S-F020','S-F021','S-F021-1','S-F022',
            'S-F024','S-F025','S-F030','S-F031','S-F033','S-F037'}
        self.assertEqual(set(REGISTRY),expected)
        self.assertTrue({'S-F001','S-F023','S-F036'} <= set(DISABLED))

    def test_eccentric_small_end_is_distinguished_from_concentric_reducer(self):
        frame=chain(2)
        frame['公称直径']=[200.,100.]
        frame.loc[0,['材料唯一码1','材料唯一码2','描述1','描述2','单位1','单位2']]=['P0','R','PIPE','ECCENTRIC REDUCER','米','个']
        frame.loc[1,['材料唯一码1','材料唯一码2','描述1','描述2','单位1','单位2']]=['R','P1','ECCENTRIC REDUCER','PIPE','个','米']
        _,rules,_=compiled(frame)
        self.assertIn('S-F011',{cause['rule'] for cause in rules.hard[1]})
        frame['描述1']=frame['描述1'].str.replace('ECCENTRIC','CONCENTRIC')
        frame['描述2']=frame['描述2'].str.replace('ECCENTRIC','CONCENTRIC')
        _,rules,_=compiled(frame)
        self.assertFalse(any(c['rule']=='S-F011' for causes in rules.hard.values() for c in causes))

    def test_long_elbow_requires_actual_pipe_on_each_side(self):
        frame=chain(2)
        frame.loc[0,['材料唯一码1','材料唯一码2','描述1','描述2','数量1','数量2','单位1','单位2']]=['P0','E','PIPE','ELBOW',3.,1.,'米','个']
        frame.loc[1,['材料唯一码1','材料唯一码2','描述1','描述2','数量1','数量2','单位1','单位2']]=['E','P1','ELBOW','PIPE',1.,3.,'个','米']
        _,rules,_=compiled(frame)
        self.assertTrue(any(r.rule=='S-F017' for r in rules.requirements))
        frame.loc[1,['材料唯一码2','描述2','数量2','单位2']]=['FL','FLANGE',12.,'个']
        _,rules,_=compiled(frame)
        self.assertFalse(any(r.rule=='S-F017' for r in rules.requirements))
        self.assertFalse(any(c['rule']=='S-F012' for causes in rules.hard.values() for c in causes))

    def test_ambiguous_tee_main_is_reported_instead_of_overwritten_distance(self):
        frame=chain(3)
        frame['焊点位置']=['0,0,0','1000,0,0','500,866.025403784,0']
        frame['材料唯一码1']=['P0','P1','P2'];frame['描述1']='PIPE';frame['单位1']='米'
        frame['材料唯一码2']='T';frame['描述2']='TEE';frame['单位2']='个'
        _,rules,_=compiled(frame)
        self.assertTrue(any(w['kind']=='tee_main_ambiguous' for w in rules.warnings))
        self.assertTrue(all(any(c['rule']=='S-F003' for c in rules.hard[i]) for i in range(3)))

    def test_branch_outlet_uses_latest_parent_end_states(self):
        frame=chain(4)
        frame['公称直径']=[200.,200.,100.,100.]
        frame['材料唯一码1']=['F0','P','P','O'];frame['材料唯一码2']=['P','F1','O','PB']
        frame['描述1']=['FLANGE','PIPE','PIPE','WELDOLET'];frame['描述2']=['PIPE','FLANGE','WELDOLET','PIPE']
        frame['单位1']=['个','米','米','个'];frame['单位2']=['米','个','个','米']
        frame.at[2,'焊接类型']='olet'
        _,rules,_=compiled(frame)
        requirement=next(r for r in rules.requirements if r.rule=='S-F022')
        self.assertIsNotNone(requirement.evaluate(np.array([False,False,True,False])))
        self.assertIsNone(requirement.evaluate(np.array([True,False,True,False])))


if __name__=='__main__':
    unittest.main()
