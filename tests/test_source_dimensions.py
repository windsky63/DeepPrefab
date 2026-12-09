import json,math,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import numpy as np
from test_engine import chain,compiled
from test_source_input import HEADER,part
from prefab_engine.policy import Policy
from prefab_engine.topology import Topology
from prefab_engine.domain import Part
from prefab_engine.source_dimensions import dimension
from prefab_engine.source_input import load_sources
from prefab_engine.source_run import run_source


class SourceDimensionTests(unittest.TestCase):
    def load(self,text):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'L.pcf';p.write_text(text,encoding='utf-8')
            return load_sources(p,jobs=1)

    def test_user_slope_tolerance_is_strict_and_not_a_source_coordinate_change(self):
        for delta,trigger in ((.001,False),(.049,False),(.05,False),(.050001,True),(.1,True)):
            with self.subTest(delta=delta):
                frame=chain(3);frame.loc[1,'焊点位置']=f'1000,100,{delta}'
                model,rules,_=compiled(frame,policy=Policy(slope_coordinate_tolerance_mm=.05))
                self.assertEqual(any(c['rule']=='S-F006' for c in rules.hard.get(0,[])),trigger)
                self.assertEqual(model.points[1][2],delta)

    def test_flange_port_length_plus_five_percent_and_pipe_actual_length_unchanged(self):
        data=self.load(HEADER+part('FLANGE',0,86,'F')+part('PIPE',86,1086,'P')+part('FLANGE',1086,1172,'G'))
        model=Topology(__import__('pandas').DataFrame(data['rows']),data,Policy())
        key=(data['components'][0]['unit'],'F')
        record=next(r for r in model.dimension_records if r['material']=='F')
        self.assertAlmostEqual(record['base_length_mm'],86)
        self.assertAlmostEqual(record['margin_mm'],4.3)
        self.assertAlmostEqual(model.parts[key].folded_length,.0903)
        pipe=next(p for p in model.parts.values() if p.kind=='pipe')
        self.assertAlmostEqual(pipe.length,1.)
        self.assertAlmostEqual(pipe.folded_length,1.05)

    def test_one_mm_slope_tolerance_boundary_on_each_axis(self):
        policy=Policy.load(Path(__file__).resolve().parents[1]/'policy.json')
        self.assertEqual(policy.slope_coordinate_tolerance_mm,1.)
        self.assertEqual(Policy().slope_coordinate_tolerance_mm,1.)
        for xyz,trigger in [((1000,100,.999999),False),((1000,100,1),False),
                            ((1000,100,1.000001),True),((1,100,100),False),
                            ((1000,1,100),False),((1000,100,-1),False),
                            ((1000,100,-1.000001),True)]:
            with self.subTest(xyz=xyz):
                frame=chain(3);frame.loc[1,'焊点位置']=','.join(map(str,xyz))
                model,rules,_=compiled(frame,policy=policy)
                self.assertEqual(any(c['rule']=='S-F006' for c in rules.hard.get(0,[])),trigger)
                self.assertEqual(model.points[1],tuple(map(float,xyz)))

    def test_margin_is_applied_once_and_is_not_coupled_to_geometry_endpoint_switch(self):
        data=self.load(HEADER+part('FLANGE',0,100,'F')+part('PIPE',100,1100,'P')+part('FLANGE',1100,1200,'G'))
        import pandas as pd
        model=Topology(pd.DataFrame(data['rows']),data,Policy())
        a=model.geometry({0,1});b=model.geometry({0,1},include_source_endpoints=False)
        self.assertAlmostEqual(a.length,1.26)
        self.assertEqual(a.length,b.length)
        self.assertEqual(a.length,model.geometry({0,1}).length)

    def test_unknown_fitting_fallback_cannot_drop_below_known_port_span(self):
        data=self.load(HEADER+part('PIPE',0,1000,'P')+part('COUPLING',1000,2000,'C')+part('PIPE',2000,3000,'Q'))
        component=next(c for c in data['components'] if c['id']=='C');component['kind']='other'
        import pandas as pd
        model=Topology(pd.DataFrame(data['rows']),data,Policy())
        r=next(r for r in model.dimension_records if r['material']=='C')
        self.assertEqual(r['status'],'estimated_fallback')
        self.assertGreaterEqual(r['accumulated_length_m'],1.05)

    def test_tee_uses_three_source_center_to_port_dimensions(self):
        points=[(-100.,0.,0.),(100.,0.,0.),(0.,60.,0.)]
        key=('U','T')
        fact=dict(kind='tee',ports=[dict(point=p) for p in points],
            tee_port_identity=dict(status='confirmed',main_points=points[:2],branch_point=points[2]),
            dimension_evidence=dict(format='PCF',points=[dict(role='CENTRE-POINT',point=(0.,0.,0.))]))
        model=SimpleNamespace(parts={key:Part(key,'tee',(),None,.5)},source_parts={key:fact})
        value,basis,_=dimension(model,key)
        self.assertEqual(value,260.)
        self.assertEqual(basis,'source_tee_center_to_port_sum')

    def test_elbow_arc_needs_actual_pipe_tangent_evidence(self):
        key=('U','E');left=('U','A');right=('U','B')
        a=(0.,100.,0.);center=(0.,0.,0.);b=(100.,0.,0.)
        def pipe(k,points):return dict(kind='pipe',ports=[dict(role='END-POINT',point=p) for p in points],geometry=points)
        facts={key:dict(kind='elbow',ports=[dict(point=a),dict(point=b)],dimension_evidence=dict(format='IDF',segments=[dict(start=a,end=center),dict(start=center,end=b)])),
            left:pipe(left,[a,(0.,1000.,0.)]),right:pipe(right,[b,(1000.,0.,0.)])}
        parts={key:Part(key,'elbow',(0,1),None,.5),left:Part(left,'pipe',(0,),.9,.9),right:Part(right,'pipe',(1,),.9,.9)}
        model=SimpleNamespace(parts=parts,source_parts=facts,source_context={'weld_provenance':[dict(point=a),dict(point=b)]})
        model.other_part=lambda i,k:parts[left if i==0 else right]
        length,basis,_=dimension(model,key)
        self.assertAlmostEqual(length,math.pi*50)
        self.assertEqual(basis,'source_elbow_arc_from_proven_tangents')
        facts[right]['ports']=[dict(role='END-POINT',point=b),dict(role='END-POINT',point=(100.,900.,0.))]
        facts[right]['geometry']=[b,(100.,900.,0.)]
        self.assertIsNone(dimension(model,key)[0])

    def test_eccentric_reducer_uses_confirmed_axial_length_not_slanted_chord(self):
        key=('U','R');left=('U','A');right=('U','B')
        a=(0.,0.,0.);b=(200.,50.,0.)
        facts={key:dict(ports=[dict(point=a),dict(point=b)]),
            left:dict(ports=[dict(role='END-POINT',point=(-1000.,0.,0.)),dict(role='END-POINT',point=a)],geometry=[(-1000.,0.,0.),a]),
            right:dict(ports=[dict(role='END-POINT',point=b),dict(role='END-POINT',point=(1200.,50.,0.))],geometry=[b,(1200.,50.,0.)])}
        parts={key:Part(key,'eccentric_reducer',(0,1),None,1.),left:Part(left,'pipe',(0,),1.,1.),right:Part(right,'pipe',(1,),1.,1.)}
        model=SimpleNamespace(parts=parts,source_parts=facts)
        model.other_part=lambda i,k:parts[left if i==0 else right]
        self.assertAlmostEqual(dimension(model,key)[0],200.)

    def test_invalid_policy_values_are_rejected(self):
        for name,value in (('slope_coordinate_tolerance_mm',-1),('source_length_margin_ratio',-1),('source_length_margin_ratio',True)):
            with TemporaryDirectory() as tmp:
                path=Path(tmp)/'p.json';path.write_text(json.dumps({name:value}),encoding='utf-8')
                with self.assertRaises(ValueError):Policy.load(path)

    def test_empty_dimension_report_is_still_readable(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'L.pcf'
            p.write_text(HEADER+part('WELD',1000,1000,'W'),encoding='utf-8')
            report=run_source(p,root/'out',Path(__file__).resolve().parents[1]/'policy.json',jobs=1)
            self.assertTrue(report['implemented_constraints_passed'])
            import pandas as pd
            self.assertEqual(len(pd.read_csv(root/'out/source_dimensions.csv')),0)

if __name__=='__main__':unittest.main()
