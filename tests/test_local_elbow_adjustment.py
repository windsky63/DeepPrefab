"""Local, non-transitive field substitutions with exact source identities."""
import unittest
import numpy as np
import pandas as pd
from test_engine import chain
from prefab_engine.topology import Topology
from prefab_engine.rules import CompiledRules
from prefab_engine.policy import Policy
from prefab_engine.validation import Validator


class LocalElbowAdjustmentChecks(unittest.TestCase):
    def facts(self, tapped=False):
        frame=chain(6,step=500.)
        for a,b in ((1,2),(3,4)):
            frame.at[a,'描述2']=frame.at[b,'描述1']='90 DEG ELBOW'
            frame.at[a,'单位2']=frame.at[b,'单位1']='个'
            frame.at[a,'数量2']=frame.at[b,'数量1']=1.
        frame['焊点位置']=['0,0,0','500,0,0','600,100,0','600,600,0','700,700,0','1200,700,0']
        if tapped:
            row=frame.iloc[2].copy()
            row['材料唯一码1']='P2';row['描述1']='PIPE';row['单位1']='米'
            row['材料唯一码2']='OLET';row['描述2']='WELDOLET';row['单位2']='个'
            row['焊点位置']='600,350,0';row['焊点编号']='TAP'
            frame=pd.concat([frame,pd.DataFrame([row])],ignore_index=True)
        top=Topology(frame)
        global_indices=[100+7*i for i in range(len(frame))]
        components=[]
        for k,p in top.parts.items():
            ends=[i for i in p.welds if not (p.kind=='pipe' and top.other_part(i,k)
                  and top.other_part(i,k).kind=='branch_outlet')]
            components.append(dict(unit=k[0],id=k[1],kind=p.kind,line='L',
                welds=[global_indices[i] for i in p.welds],length_m=p.length,
                ports=[dict(point=top.points[i],role='END-POINT',tap=False) for i in ends],
                type_evidence=dict(geometry_role=p.kind)))
        provenance=[dict(source_status='bound',materials=[list(k) for k in top.parts_by_weld[i]],
                         connection_points=[top.points[i]]) for i in range(len(frame))]
        return frame,dict(components=components,weld_provenance=provenance,global_indices=global_indices)

    def compile(self,frame,context,enabled=True):
        model=Topology(frame,context)
        policy=Policy(local_elbow_adjustment_substitution=enabled)
        empty=(pd.DataFrame(columns=['设备法兰口坐标']),pd.DataFrame(columns=['管线号','设备位号','设备法兰口坐标']))
        return model,CompiledRules(model,policy,empty),policy

    def first_run(self,rules):
        return next(r for r in rules.requirements if r.rule=='S-F016' and r.ends==(0,1))

    def test_opposite_F_satisfies_but_both_S_cannot(self):
        frame,context=self.facts()
        model,rules,policy=self.compile(frame,context)
        req=self.first_run(rules)
        self.assertEqual(req.ends,(0,1));self.assertEqual(req.external,(2,))
        state=np.ones(len(frame),dtype=bool);state[2]=False
        self.assertIsNone(req.evaluate(state))
        state[2]=True
        self.assertIsNotNone(req.evaluate(state))
        self.assertTrue(any(v.rule=='S-F016' for v in Validator(model,rules,policy).check_change(state,(2,))))

    def test_substitution_never_traverses_second_elbow(self):
        frame,context=self.facts();_,rules,_=self.compile(frame,context)
        state=np.ones(len(frame),dtype=bool);state[4]=False
        # Middle run can use weld 4 across its elbow. First run cannot inherit it.
        middle=next(r for r in rules.requirements if r.rule=='S-F016' and r.ends==(2,3))
        self.assertIsNone(middle.evaluate(state))
        self.assertIsNotNone(self.first_run(rules).evaluate(state))

    def test_tapped_main_pipe_is_allowed_but_tap_F_does_not_substitute(self):
        frame,context=self.facts(tapped=True);_,rules,_=self.compile(frame,context)
        req=self.first_run(rules)
        self.assertEqual(req.external,(2,))
        self.assertEqual(len(next(c for c in context['components'] if c['id']=='P2')['welds']),3)
        state=np.ones(len(frame),dtype=bool);state[6]=False
        self.assertIsNotNone(req.evaluate(state))
        state[2]=False
        self.assertIsNone(req.evaluate(state))

    def test_bad_identity_or_conflict_keeps_original_requirement(self):
        for failure in ('index','role','binding','ports'):
            frame,context=self.facts()
            elbow=next(c for c in context['components'] if c['id']=='P1')
            if failure=='index': elbow['welds']=[107,999]
            if failure=='role': elbow['type_evidence']['source_conflict']=True
            if failure=='binding':context['weld_provenance'][2]['source_status']='ambiguous'
            if failure=='ports':elbow['ports'][1]['point']=elbow['ports'][0]['point']
            _,rules,_=self.compile(frame,context)
            req=self.first_run(rules)
            self.assertEqual(req.external,())
            state=np.ones(len(frame),dtype=bool);state[2]=False
            self.assertIsNotNone(req.evaluate(state))

    def test_original_keys_ranges_candidates_preserved(self):
        frame,context=self.facts()
        _,old,_=self.compile(frame,context,False);_,new,_=self.compile(frame,context)
        before={r.key:(r.ends,r.choices) for r in old.requirements if r.rule=='S-F016'}
        after={r.key:(r.ends,r.choices) for r in new.requirements if r.rule=='S-F016'}
        self.assertEqual(before,after)
        self.assertEqual(self.first_run(old).external,())

    def test_existing_idf_normalized_joint_uses_exact_shared_ports_only(self):
        frame,context=self.facts()
        for p in context['weld_provenance']:
            p['point']=p.pop('connection_points')[0]
            p['origin']='missing_weld_joint'
        _,rules,_=self.compile(frame,context)
        self.assertEqual(self.first_run(rules).external,(2,))
        self.assertTrue(all(x=='existing_normalized_joint_exact_shared_port'
            for a in rules.adjustment_substitution_audit for x in a['connection_evidence']))
        context['weld_provenance'][2]['point']=(601.,100.,0.)
        _,rules,_=self.compile(frame,context)
        self.assertEqual(self.first_run(rules).external,())
        context['weld_provenance'][2]['point']=(600.,100.,0.)
        context['weld_provenance'][2]['origin']='source'
        _,rules,_=self.compile(frame,context)
        self.assertEqual(self.first_run(rules).external,())

    def test_fixed_and_transport_requirements_are_not_waived(self):
        frame,context=self.facts();model,rules,policy=self.compile(frame,context)
        rules.hard[1]=[dict(rule='S-F004',reason='fixed eleven metre protection')]
        trial=np.zeros(len(frame),dtype=bool);trial[1]=True
        self.assertTrue(any(v.rule=='S-F004' for v in Validator(model,rules,policy).check_change(trial,(1,))))
        del rules.hard[1]
        model.points=((-13000.,0.,0.),)+model.points[1:]
        self.assertTrue(any(v.rule=='S-F018' for v in Validator(model,rules,policy).check_change(trial,(1,))))


if __name__=='__main__':unittest.main()
