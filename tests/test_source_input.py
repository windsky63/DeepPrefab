import json
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from prefab_engine.source_input import load_sources
from prefab_engine.source_types import component_kind
from prefab_engine.source_run import run_source
from prefab_engine.topology import Topology
from prefab_engine.io import COLUMNS
from prefab_engine.rules import CompiledRules
from prefab_engine.policy import Policy

HEADER='UNITS-BORE MM\nUNITS-CO-ORDS MM\nPIPELINE-REFERENCE L\n'

def part(kind,a,b,identifier,description=None,ends=('BW','BW'),uci=None,skey=None):
    default={'PIPE':'PIPE','FLANGE':'FLWN','VALVE':'VGFL','INSTRUMENT':'INBW','WELD':'WS','GASKET':'GASK','PIPE-FIXED':'FPFL'}
    return '\n'.join([kind,f'    COMPONENT-IDENTIFIER {identifier}',f'    UCI {uci or identifier}',
        f'    END-POINT {a} 0 0 100 {ends[0]}',f'    END-POINT {b} 0 0 100 {ends[1]}',
        f'    SKEY {skey or default.get(kind,"NONE")}',f'    ITEM-CODE C-{identifier}',
        f'    ITEM-DESCRIPTION {description or kind}'])+'\n'

def compile_source(data):
    model=Topology(pd.DataFrame(data['rows'],columns=COLUMNS),data)
    empty=(pd.DataFrame(columns=['设备法兰口坐标']),pd.DataFrame(columns=['管线号','设备位号','设备法兰口坐标']))
    return model,CompiledRules(model,Policy(),empty)

class SourceInputTests(unittest.TestCase):
    def source(self,folder,text,name='L.pcf'):
        path=Path(folder)/name;path.write_text(text,encoding='utf-8');return path

    def test_explicit_weld_is_bound_once_and_keeps_its_uci(self):
        with TemporaryDirectory() as t:
            path=self.source(t,HEADER+part('PIPE',1000,2000,'P')+part('FLANGE',2000,2100,'F')+part('WELD',2000,2000,'W'))
            data=load_sources(path,jobs=1)
            self.assertEqual(len(data['rows']),1)
            self.assertEqual(data['weld_provenance'][0]['origin'],'source')
            self.assertEqual(data['weld_provenance'][0]['source_uid'],'W')
            self.assertEqual(data['weld_provenance'][0]['source_status'],'bound')
            self.assertEqual(len(data['weld_provenance'][0]['materials']),2)

    def test_flanged_faces_without_gasket_are_not_new_welds(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P1')+part('FLANGE',2000,2100,'F1',ends=('BW','FL'))+part('FLANGE',2100,2200,'F2',ends=('FL','BW'))+part('PIPE',2200,3200,'P2')
            data=load_sources(self.source(t,text),jobs=1)
            self.assertEqual(len(data['rows']),2)
            self.assertNotIn('2100,0,0',[r['焊点位置'] for r in data['rows']])

    def test_explicit_weld_uses_both_source_endpoints_across_fitting_allowance(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P')+part('FLANGE',2004.763,2100,'F')
            text+='WELD\n    COMPONENT-IDENTIFIER W\n    MASTER-COMPONENT-IDENTIFIER P\n    UCI W\n    END-POINT 2004.763 0 0 100\n    END-POINT 2000 0 0 100\n'
            data=load_sources(self.source(t,text),jobs=1)
            self.assertEqual(len(data['rows']),1)
            self.assertEqual(data['weld_provenance'][0]['source_status'],'bound')
            self.assertEqual(data['weld_provenance'][0]['connection_points'],[(2004.763,0.,0.),(2000.,0.,0.)])
            self.assertEqual(set(k[1] for k in data['weld_provenance'][0]['materials']),{'P','F'})

    def test_source_rounding_match_does_not_choose_between_multiple_materials(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P')+part('FLANGE',2000.001,2100,'F')+part('WELD',2000,2000,'W')
            data=load_sources(self.source(t,text),jobs=1)
            self.assertEqual(data['weld_provenance'][0]['source_status'],'bound')
            text+=part('ELBOW',2000.002,2200,'E')
            data=load_sources(self.source(t,text),jobs=1)
            w=next(w for w in data['weld_provenance'] if w['source_uid']=='W')
            self.assertEqual(w['source_status'],'unbound')

    def test_instrument_source_type_overrides_capillary_and_viewer_shape(self):
        for source in ('INSTRUMENT','INSTRUMENT-ANGLE','INSTRUMENT-TEE'):
            self.assertEqual(component_kind(source,(),'', 'PRESSURE TRANSMITTER WITH CAPILLARY','C')[0],'instrument')
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P')+part('INSTRUMENT',2000,2100,'I',description='OPAQUE 008',ends=('SW','SW'))
            data=load_sources(self.source(t,text),jobs=1);model,rules=compile_source(data)
            self.assertIn('instrument',(model.kind(0,1),model.kind(0,2)))
            self.assertIn('S-F007',{r['rule'] for r in rules.hard[0]})

    def test_branch_marker_and_support_are_not_physical_tee_or_pipe_materials(self):
        self.assertEqual(component_kind('TEE-STUB')[0],'branch_marker')
        self.assertEqual(component_kind('SUPPORT',description='PIPE SUPPORT')[0],'support')
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P')+part('FLANGE',2000,2100,'F')+part('WELD',2000,2000,'W')
            text+='TEE-STUB\n    COMPONENT-IDENTIFIER T\n    CENTRE-POINT 2000 0 0 100\n    BRANCH1-POINT 2000 0 0 100\n    SKEY TERF\n'
            text+='SUPPORT\n    CO-ORDS 2000 0 0 100\n    ITEM-DESCRIPTION PIPE SUPPORT\n'
            data=load_sources(self.source(t,text),jobs=1)
            w=next(w for w in data['weld_provenance'] if w['source_uid']=='W')
            self.assertEqual(w['source_status'],'bound')
            self.assertEqual(set(k[1] for k in w['materials']),{'P','F'})

    def test_idf_record_type_is_used_with_opaque_description(self):
        with TemporaryDirectory() as t:
            text='-6 IDF-L\n100 100000 0 0 200000 0 0 64 1 0 0 PIPE 0 0\n90 200000 0 0 210000 0 0 64 2 0 0 INBW 0 0\n-20 P\n-21 PIPE\n-20 I\n-21 OPAQUE 008\n'
            data=load_sources(self.source(t,text,'L.idf'),jobs=1);model,rules=compile_source(data)
            self.assertEqual(len(data['rows']),1)
            self.assertIn('S-F007',{r['rule'] for r in rules.hard[0]})
            self.assertTrue(any(c['kind']=='instrument' and c['type_basis']=='skey_fallback' for c in data['components']))

    def test_source_assembly_joins_adjustment_but_not_transport_components(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('FLANGE',900,1000,'F0')+part('PIPE',1000,2000,'P1')+part('FLANGE',2000,2100,'F1',ends=('BW','FL'))+part('GASKET',2100,2103,'G1',ends=('FL','FL'))+part('VALVE',2103,2303,'V',ends=('FL','FL'))+part('GASKET',2303,2306,'G2',ends=('FL','FL'))+part('FLANGE',2306,2406,'F2',ends=('FL','BW'))+part('PIPE',2406,3406,'P2')+part('FLANGE',3406,3506,'F3')
            data=load_sources(self.source(t,text),jobs=1)
            self.assertEqual(len(data['rows']),4)
            self.assertEqual(len(data['assembly_links']),1)
            model,rules=compile_source(data)
            self.assertEqual(len(model.components(np.ones(4,dtype=bool),range(4))),2)
            self.assertEqual(len([r for r in rules.requirements if r.rule=='S-F016']),1)

    def test_manufactured_fixed_pipe_length_is_geometric_and_not_stock_split(self):
        with TemporaryDirectory() as t:
            data=load_sources(self.source(t,HEADER+part('PIPE-FIXED',1000,2500,'P',description='PIPE FLGD',ends=('FL','FL'))),jobs=1)
            pipe=next(c for c in data['components'] if c['kind']=='pipe')
            self.assertEqual(pipe['length_m'],1.5)
            self.assertFalse(data['rows'])

    def test_long_pipe_stock_joints_are_separately_derived_and_respect_11m(self):
        with TemporaryDirectory() as t:
            data=load_sources(self.source(t,HEADER+part('PIPE',1000,26000,'P')),jobs=1)
            self.assertEqual([round(c['length_m'],3) for c in data['components']],[12.,12.,1.])
            self.assertEqual([w['origin'] for w in data['weld_provenance']],['stock_split','stock_split'])
            model,rules=compile_source(data)
            self.assertTrue(all(any(c['rule']=='S-F004' for c in rules.hard[i]) for i in range(2)))

    def test_duplicate_source_uci_is_not_counted_twice_across_files(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P')+part('FLANGE',2000,2100,'F')+part('WELD',2000,2000,'W')
            self.source(t,text,'A.pcf');self.source(t,text,'B.pcf')
            data=load_sources(t,jobs=1)
            self.assertEqual(len(data['rows']),1)
            self.assertEqual(len(data['weld_provenance'][0]['refs']),2)

    def test_missing_units_rejects_instead_of_silently_assuming_mm(self):
        with TemporaryDirectory() as t:
            with self.assertRaises(ValueError):load_sources(self.source(t,part('PIPE',1000,2000,'P')),jobs=1)

    def test_multi_pipeline_idf_is_read_without_rewriting_source(self):
        with TemporaryDirectory() as t:
            text='-6 A\n100 100000 0 0 200000 0 0 64 1 0 0 PIPE 0 0\n90 200000 0 0 210000 0 0 64 2 0 0 INBW 0 0\n999 0 0 0 0 0 0 0 0 0 0 NONE 0 0\n-6 B\n100 300000 0 0 400000 0 0 64 1 0 0 PIPE 0 0\n90 400000 0 0 410000 0 0 64 2 0 0 INBW 0 0\n999 0 0 0 0 0 0 0 0 0 0 NONE 0 0\n-20 P\n-21 PIPE\n-20 I\n-21 OPAQUE 008\n'
            path=self.source(t,text,'multi.idf');data=load_sources(path,jobs=1)
            self.assertEqual(path.read_text(encoding='utf-8'),text)
            self.assertEqual({r['管线号'] for r in data['rows']},{'A','B'})
            self.assertEqual(len(data['rows']),2)
            self.assertFalse((Path(t)/'newidf').exists())

    def test_stock_split_avoids_millimetre_tail_without_exceeding_stock_length(self):
        with TemporaryDirectory() as t:
            data=load_sources(self.source(t,HEADER+part('PIPE',1000,25001,'P')),jobs=1)
            lengths=[c['length_m'] for c in data['components']]
            self.assertTrue(all(.199999<=x<=12.000001 for x in lengths))
            self.assertAlmostEqual(sum(lengths),24.001)

    def test_pipe_fragments_with_same_uci_and_local_id_form_one_physical_pipe(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('FLANGE',900,1000,'F')+part('PIPE',1000,2000,'P')+part('PIPE',2000,3000,'P')+part('WELD',1000,1000,'W')
            data=load_sources(self.source(t,text),jobs=1)
            pipes=[c for c in data['components'] if c['kind']=='pipe']
            self.assertEqual(len(pipes),1)
            self.assertEqual(pipes[0]['length_m'],2.)
            self.assertEqual(data['weld_provenance'][0]['source_status'],'bound')
            self.assertEqual(len(data['rows']),1)

    def test_olet_centre_connection_binds_branch_dn_to_larger_host_pipe(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P')+part('PIPE',2000,3000,'P')
            text+='OLET\n    COMPONENT-IDENTIFIER 24\n    UCI O\n    CENTRE-POINT 2000 0 0 100\n    BRANCH1-POINT 2000 0 200 20 SW\n    SKEY SKSW\n    ITEM-CODE OLET-C\n'
            text+='PIPE\n    COMPONENT-IDENTIFIER B\n    UCI B\n    END-POINT 2000 0 200 20 BW\n    END-POINT 2000 0 400 20 BW\n    ITEM-CODE B-C\n'
            text+='WELD\n    COMPONENT-IDENTIFIER 25\n    MASTER-COMPONENT-IDENTIFIER 24\n    UCI ROOT-W\n    END-POINT 2000 0 0 20\n'
            data=load_sources(self.source(t,text),jobs=1)
            root=next(w for w in data['weld_provenance'] if w['source_uid']=='ROOT-W')
            self.assertEqual(root['source_status'],'bound')
            self.assertEqual(root['dn'],20.)
            self.assertEqual(len([w for w in data['weld_provenance'] if w['point']==(2000.,0.,0.)]),1)

    def test_merging_rounded_pipe_fragments_preserves_original_weld_endpoint(self):
        with TemporaryDirectory() as t:
            text=HEADER+part('PIPE',1000,2000,'P')
            text+='PIPE\n    COMPONENT-IDENTIFIER P\n    UCI P\n    END-POINT 2000 0 0 100 BW\n    END-POINT 3000 0 0.001 100 BW\n    ITEM-CODE C-P\n'
            text+='FLANGE\n    COMPONENT-IDENTIFIER F\n    UCI F\n    END-POINT 3000 0 0.001 100 BW\n    END-POINT 3100 0 0.001 100 FL\n    ITEM-CODE C-F\n'
            text+='WELD\n    COMPONENT-IDENTIFIER W\n    UCI W\n    END-POINT 3000 0 0.001 100\n'
            data=load_sources(self.source(t,text),jobs=1)
            pipe=next(c for c in data['components'] if c['kind']=='pipe')
            self.assertEqual(pipe['ports'][-1]['point'],(3000.,0.,.001))
            self.assertEqual(data['weld_provenance'][0]['source_status'],'bound')
            self.assertEqual(len(data['rows']),1)

    def test_primary_entry_outputs_workbook_with_source_types_and_weld_provenance(self):
        with TemporaryDirectory() as t:
            folder=Path(t);path=self.source(t,HEADER+part('PIPE',1000,2000,'P')+part('INSTRUMENT',2000,2100,'I',description='OPAQUE 008',ends=('SW','SW')))
            report=run_source(path,folder/'result',Path(__file__).resolve().parents[1]/'policy.json',jobs=1)
            self.assertTrue(report['implemented_constraints_passed'])
            self.assertTrue(report['source_weld_coverage_complete'])
            result=pd.read_excel(folder/'result/result-运行后.xlsx')
            self.assertEqual(result['焊点类型'].tolist(),['F'])
            with pd.ExcelFile(folder/'result/result-运行后.xlsx') as book:
                self.assertIn('焊口来源',book.sheet_names)
                self.assertIn('元件类型及长度',book.sheet_names)
            self.assertEqual(json.loads((folder/'result/source_summary.json').read_text(encoding='utf-8'))['output_welds'],1)

if __name__=='__main__':unittest.main()
