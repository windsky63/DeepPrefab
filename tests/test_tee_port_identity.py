import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from itertools import permutations
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prefab_engine.tee_ports import tee_port_identity, tee_weld_ends, partial_tee_branch
from prefab_engine.source_input import load_sources
from test_source_input import compile_source, HEADER


def ports(points, roles=('END-POINT','END-POINT','BRANCH1-POINT')):
    return [dict(point=p, role=role, dn=100) for p,role in zip(points,roles)]


class TeePortIdentityTests(unittest.TestCase):
    def test_partial_tee_branch_fixed_with_one_or_two_welds_and_reference(self):
        for main_pipe in (False, True):
            for billable in (False, True):
                with self.subTest(main_pipe=main_pipe,billable=billable), TemporaryDirectory() as tmp:
                    data=self.partial_source(tmp,main_pipe=main_pipe)
                    tee=next(c for c in data['components'] if c['kind']=='tee')
                    tee['outputs_material']=billable
                    model,rules=compile_source(data);key=(tee['unit'],tee['id'])
                    branch,basis=partial_tee_branch(model,key,model.parts[key].welds)
                    self.assertIsNotNone(branch,basis)
                    self.assertEqual(len(model.parts[key].welds),2 if main_pipe else 1)
                    actual={i for i,causes in rules.hard.items() if any(c['rule']=='S-F003' for c in causes)}
                    self.assertEqual(actual,{branch})

    def test_partial_tee_short_flange_exception_and_missing_branch(self):
        with TemporaryDirectory() as tmp:
            data=self.partial_source(tmp,short_flange=True)
            model,rules=compile_source(data)
            self.assertFalse(any(c['rule']=='S-F003' for causes in rules.hard.values() for c in causes))
            self.assertEqual(len(rules.adjustment_exempt),2)
        with TemporaryDirectory() as tmp:
            data=self.partial_source(tmp,main_pipe=True,branch_pipe=False)
            model,rules=compile_source(data)
            self.assertFalse(any(c['rule']=='S-F003' for causes in rules.hard.values() for c in causes))
            self.assertTrue(any(w['reason']=='source_tee_branch_has_no_weld' for w in rules.warnings if w['kind']=='partial_tee_branch_unconfirmed'))

    def test_partial_reference_requires_bound_unique_joint(self):
        with TemporaryDirectory() as tmp:
            data=self.partial_source(tmp)
            tee=next(c for c in data['components'] if c['kind']=='tee');tee['outputs_material']=False
            model,_=compile_source(data);key=(tee['unit'],tee['id']);ends=model.parts[key].welds
            weld=data['weld_provenance'][ends[0]]
            weld['source_status']='unbound'
            self.assertEqual(partial_tee_branch(model,key,ends),(None,'source_tee_reference_joint_ownership_unconfirmed'))
            weld['source_status']='bound'
            weld['connection_points']=[tee['tee_port_identity']['branch_point'],tee['tee_port_identity']['main_points'][0]]
            self.assertEqual(partial_tee_branch(model,key,ends),(None,'source_tee_port_weld_mapping_not_unique'))

    def partial_source(self,tmp,main_pipe=False,branch_pipe=True,short_flange=False):
        text=HEADER+'TEE\n    UCI T\n    END-POINT 1000 1000 1000 100 BW\n    END-POINT 1200 1000 1000 100 BW\n    CENTRE-POINT 1100 1000 1000\n    BRANCH1-POINT 1100 2000 1000 100 BW\n    ITEM-DESCRIPTION TEE\n'
        if main_pipe:
            text+='PIPE\n    UCI M\n    END-POINT 0 1000 1000 100 BW\n    END-POINT 1000 1000 1000 100 BW\n    ITEM-DESCRIPTION PIPE\n'
        if branch_pipe:
            end=2200 if short_flange else 3000
            text+=f'PIPE\n    UCI P\n    END-POINT 1100 2000 1000 100 BW\n    END-POINT 1100 {end} 1000 100 BW\n    ITEM-DESCRIPTION PIPE\n'
        if short_flange:
            text+='FLANGE\n    UCI F\n    END-POINT 1100 2200 1000 100 BW\n    END-POINT 1100 2250 1000 100 FL\n    SKEY FLWN\n    ITEM-DESCRIPTION FLANGE\n'
        path=Path(tmp)/'L.pcf';path.write_text(text,encoding='utf-8')
        return load_sources(path,jobs=1)

    def test_pcf_explicit_branch_overrides_longest_pair(self):
        with TemporaryDirectory() as tmp:
            text=HEADER+'TEE\n    UCI T\n    END-POINT 1000 1000 1000 100 BW\n    END-POINT 1200 1000 1000 100 BW\n    CENTRE-POINT 1100 1000 1000\n    BRANCH1-POINT 1100 2000 1000 100 BW\n    ITEM-DESCRIPTION TEE\n'
            for uid,a,b in [('A','0 1000 1000','1000 1000 1000'),('B','1200 1000 1000','2200 1000 1000'),('C','1100 2000 1000','1100 3000 1000')]:
                text+=f'PIPE\n    UCI {uid}\n    END-POINT {a} 100 BW\n    END-POINT {b} 100 BW\n    ITEM-DESCRIPTION PIPE\n'
            path=Path(tmp)/'L.pcf';path.write_text(text,encoding='utf-8')
            data=load_sources(path,jobs=1);model,rules=compile_source(data)
            tee=next(c for c in data['components'] if c['kind']=='tee')
            self.assertEqual(len(tee['welds']),3)
            actual={i for i,causes in rules.hard.items() if any(c['rule']=='S-F003' for c in causes)}
            self.assertEqual({model.points[i] for i in actual},{(1100.,2000.,1000.)})

    def test_idf_role_is_geometric_and_independent_of_record_code(self):
        points=[(-100.,0.,0.),(100.,0.,0.),(0.,60.,0.)]
        for codes in permutations((45,46,47)):
            segments=[dict(identifier=code,start=(0.,0.,0.),end=p) for code,p in zip(codes,points)]
            result=tee_port_identity(ports(points,('END-POINT',)*3),'IDF',segments)
            self.assertEqual(result['branch_point'],points[2])
            self.assertEqual(result['basis'],'idf_shared_center_opposed_legs')

    def test_idf_parser_retains_segment_facts(self):
        with TemporaryDirectory() as tmp:
            text='-6 IDF-L\n45 100000 100000 100000 110000 100000 100000 64 1 0 0 TEBW 0 0\n46 110000 100000 100000 120000 100000 100000 64 0 0 0 TEBW 0 0\n47 110000 100000 100000 110000 106000 100000 64 0 0 0 TEBW 0 0\n-20 T\n-21 TEE\n'
            path=Path(tmp)/'L.idf';path.write_text(text,encoding='utf-8')
            data=load_sources(path,jobs=1)
            tee=next(c for c in data['components'] if c['kind']=='tee')
            self.assertEqual(len(tee['tee_source_segments']),3)
            self.assertEqual(tee['tee_port_identity']['branch_point'],(1100.,1060.,1000.))

    def test_invalid_or_bent_idf_main_is_not_guessed(self):
        points=[(-100.,0.,0.),(100.,10.,0.),(0.,60.,0.)]
        segments=[dict(identifier=code,start=(0.,0.,0.),end=p) for code,p in zip((45,46,47),points)]
        self.assertEqual(tee_port_identity(ports(points),'IDF',segments)['status'],'unconfirmed')
        self.assertEqual(tee_port_identity(ports([points[0]]*3),'PCF')['status'],'unconfirmed')

    def test_weld_mapping_uses_both_gap_sides_and_rejects_ambiguity(self):
        points=[(-100.,0.,0.),(100.,0.,0.),(0.,60.,0.)];key=('U','T')
        identity=tee_port_identity(ports(points),'PCF')
        welds=[dict(source_status='bound',materials=[key,('U','P')],point=(999.,0.,0.),connection_points=[(999.,0.,0.),p]) for p in points]
        model=SimpleNamespace(source_parts={key:dict(tee_port_identity=identity)},source_context={'weld_provenance':welds})
        self.assertEqual(tee_weld_ends(model,key,(0,1,2))[0],(0,1,2))
        welds[0]['materials']=[key]
        welds[0]['source_status']='unbound'
        self.assertEqual(tee_weld_ends(model,key,(0,1,2))[0],(0,1,2))
        welds[2]['connection_points'].append(points[0])
        self.assertIsNone(tee_weld_ends(model,key,(0,1,2))[0])


if __name__=='__main__':unittest.main()
