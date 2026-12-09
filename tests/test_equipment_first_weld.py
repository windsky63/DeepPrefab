from pathlib import Path
from tempfile import TemporaryDirectory
import json,unittest
import pandas as pd
from test_source_input import HEADER,part,compile_source
from prefab_engine.source_input import load_sources
from prefab_engine.source_run import run_source
from prefab_engine.equipment_ports import equipment_first_welds


def chain(valve=True,zero=False):
    end=0 if zero else 3
    text=HEADER+'END-CONNECTION-EQUIPMENT\n    CO-ORDS 0 0 0\n    CONNECTION-REFERENCE E/N1$4 in RFFE 300\n'
    text+=part('GASKET',0,end,'G1',ends=('FL','FL'))
    if valve:
        text+=part('VALVE',end,end+100,'V',ends=('FL','FL'))
        text+=part('GASKET',end+100,end+103,'G2',ends=('FL','FL'))
        end+=103
    text+=part('FLANGE',end,end+100,'F1',ends=('FL','BW'))
    text+=part('PIPE',end+100,end+1100,'P')
    text+=part('FLANGE',end+1100,end+1200,'F2',ends=('BW','FL'))
    return text


class EquipmentFirstWeldTests(unittest.TestCase):
    def load(self,text):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'L.pcf';p.write_text(text,encoding='utf-8')
            return load_sources(p,jobs=1)

    def test_gasket_valve_chain_stops_at_first_weld(self):
        data=self.load(chain());model,rules=compile_source(data)
        facts=data['equipment_first_weld_requirements']
        self.assertEqual(len(facts),1)
        self.assertEqual(facts[0]['weld_point'],(206.,0.,0.))
        self.assertEqual([k[1] for k in facts[0]['materials']],['G1','V','G2','F1'])
        targets={i for i,c in rules.hard.items() if any(x['rule']=='S-F010' for x in c)}
        self.assertEqual(targets,{facts[0]['weld_index']})
        self.assertEqual(len(model.rows),2)

    def test_zero_thickness_gasket(self):
        data=self.load(chain(valve=False,zero=True))
        self.assertEqual([f['weld_point'] for f in data['equipment_first_weld_requirements']],[(100.,0.,0.)])

    def test_direct_equipment_weld_and_gap_connection(self):
        text=HEADER+part('PIPE',0,1000,'P')
        text+='WELD\n    UCI W\n    END-POINT 0 0 0 100\n    END-POINT 0 0 0 100\n'
        text+='END-CONNECTION-EQUIPMENT\n    CO-ORDS 0 0 0\n    CONNECTION-REFERENCE E/N1\n'
        data=self.load(text)
        self.assertEqual(len(data['equipment_first_weld_requirements']),1)
        data=self.load(chain(valve=False))
        material={(c['unit'],c['id']):c for c in data['components']}
        w=data['weld_provenance'][0]
        w['connection_points']=[w['point'],(w['point'][0]+4.763,0.,0.)]
        w['point']=w['connection_points'][1]
        facts,_,_=equipment_first_welds(material,data['interfaces'],data['weld_provenance'])
        self.assertEqual(facts[0]['weld_index'],0)

    def test_ambiguous_route_and_no_weld_are_reported(self):
        for extra in (part('FLANGE',3,203,'FX',ends=('FL','BW')),):
            data=self.load(chain(valve=False)+extra)
            self.assertFalse(data['equipment_first_weld_requirements'])
            self.assertEqual(data['equipment_first_weld_audit'][0]['status'],'connection_ambiguous')
        data=self.load(HEADER+part('GASKET',0,3,'G',ends=('FL','FL'))+
            'END-CONNECTION-EQUIPMENT\n    CO-ORDS 0 0 0\n    CONNECTION-REFERENCE E/N1\n')
        self.assertFalse(data['equipment_first_weld_requirements'])
        self.assertTrue(any(x['kind']=='equipment_first_weld_unconfirmed' for x in data['warnings']))

    def test_does_not_take_nearby_weld_or_cross_pipeline(self):
        data=self.load(chain(valve=False));materials={(c['unit'],c['id']):c for c in data['components']}
        interface=data['interfaces'][0]
        interface['points']=[(.1,0.,0.)]
        self.assertFalse(equipment_first_welds(materials,[interface],data['weld_provenance'])[0])
        interface['points']=[(0.,0.,0.)]
        data['weld_provenance'][0]['line']='OTHER'
        facts,audit,_=equipment_first_welds(materials,[interface],data['weld_provenance'])
        self.assertFalse(facts)
        self.assertEqual(audit[0]['status'],'first_weld_pipeline_conflict')

    def test_unsupported_branch_is_not_traversed(self):
        data=self.load(chain(valve=False));materials={(c['unit'],c['id']):c for c in data['components']}
        next(c for c in materials.values() if c['id']=='F1')['kind']='tee'
        self.assertFalse(equipment_first_welds(materials,data['interfaces'],data['weld_provenance'])[0])

    def test_confirmed_two_flanged_misc_faces_can_be_traversed(self):
        data=self.load(chain());materials={(c['unit'],c['id']):c for c in data['components']}
        component=next(c for c in materials.values() if c['id']=='V')
        component.update(kind='other',source_type='MISC-COMPONENT')
        self.assertEqual(len(equipment_first_welds(materials,data['interfaces'],data['weld_provenance'])[0]),1)
        component['ports'][0]['end_type']=''
        self.assertFalse(equipment_first_welds(materials,data['interfaces'],data['weld_provenance'])[0])

    def test_unit_index_remapping_and_result_audit(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source'
            for unit in ('A','B'):
                folder=source/unit;folder.mkdir(parents=True)
                (folder/'L.pcf').write_text(chain(),encoding='utf-8')
            policy=Path(__file__).resolve().parents[1]/'policy.json'
            output=root/'result';report=run_source(source,output,policy,jobs=1)
            self.assertTrue(report['implemented_constraints_passed'])
            result=pd.read_excel(output/'result-运行后.xlsx')
            self.assertEqual(len(result),4)
            self.assertTrue(result.loc[result['焊点位置'].eq('206,0,0'),'焊点类型'].eq('F').all())
            with pd.ExcelFile(output/'result-运行后.xlsx') as workbook:
                self.assertIn('设备首道焊口追踪',workbook.sheet_names)
            self.assertEqual(report['source_summary']['equipment_first_welds'],2)

    def test_preserved_parser_chain_repairs_missing_port_without_skipping_weld(self):
        data=self.load(chain());materials={(c['unit'],c['id']):c for c in data['components']}
        iface=next(x for x in data['interfaces'] if x['source_type']=='END-CONNECTION-EQUIPMENT')
        path=[]
        for uid in ('G1','V','G2','F1'):
            c=next(c for c in materials.values() if c['id']==uid)
            path.append(dict(source_line=c['source_line'],code=110,
                entry=c['ports'][0]['point'],exit=c['ports'][1]['point']))
        iface['parser_anchor']=dict(basis='idf_flange_sequence',path_ports=path)
        gasket=next(c for c in materials.values() if c['id']=='G1')
        gasket['ports']=gasket['ports'][1:]  # Reproduce a normalized display part losing its first port.
        facts,_,_=equipment_first_welds(materials,[iface],data['weld_provenance'])
        self.assertEqual(facts[0]['weld_point'],(206.,0.,0.))
        original=data['weld_provenance'][0]
        prior=dict(original,index=len(data['weld_provenance']),point=(3.,0.,0.),
            materials=[next(k for k in materials if k[1]=='G1'),next(k for k in materials if k[1]=='V')])
        facts,_,_=equipment_first_welds(materials,[iface],data['weld_provenance']+[prior])
        self.assertEqual(facts[0]['weld_point'],(3.,0.,0.))
        path[1]['entry']=(3.1,0.,0.)
        self.assertFalse(equipment_first_welds(materials,[iface],data['weld_provenance'])[0])

if __name__=='__main__':unittest.main()
