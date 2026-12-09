from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import numpy as np

from test_source_input import HEADER,part,compile_source
from prefab_engine.source_input import load_sources
from prefab_engine.equipment_paths import equipment_interface_paths
from prefab_engine.equipment_path_branches import source_branch_links


class EquipmentPathsTests(unittest.TestCase):
    def load_stub_loop(self):
        def component(kind,a,b,uid,extra=''):
            return (f'{kind}\n    UCI {uid}\n    END-POINT '+ ' '.join(map(str,a))+' 100\n'
                    +'    END-POINT '+' '.join(map(str,b))+' 100\n'+extra)
        text=HEADER
        for z,nozzle in [(0,'N1'),(1000,'N2')]:
            text+=f'END-CONNECTION-EQUIPMENT\n    CO-ORDS 0 0 {z}\n    CONNECTION-REFERENCE E/{nozzle}\n'
            text+=component('FLANGE',(0,0,z),(100,0,z),f'F{z}')
            text+=component('PIPE',(100,0,z),(300,0,z),f'P{z}')
            text+=component('WELD',(300,0,z),(300,0,z),f'W{z}')
            text+=f'TEE-STUB\n    CENTRE-POINT 400 0 {z}\n    BRANCH1-POINT 300 0 {z} 100\n'
        text+=component('PIPE',(400,0,-100),(400,0,1100),'HOST')
        text+=component('FLANGE',(400,0,-200),(400,0,-100),'HF1')
        text+=component('FLANGE',(400,0,1100),(400,0,1200),'HF2')
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'L.pcf';p.write_text(text,encoding='utf-8')
            return load_sources(p,jobs=1)

    def load(self,device2='E/N2'):
        text=HEADER
        text+='END-CONNECTION-EQUIPMENT\n    CO-ORDS 0 0 0\n    CONNECTION-REFERENCE E/N1\n'
        text+=f'END-CONNECTION-EQUIPMENT\n    CO-ORDS 3200 0 0\n    CONNECTION-REFERENCE {device2}\n'
        text+=part('FLANGE',0,100,'F1',ends=('FL','BW'))
        for n in range(3):text+=part('PIPE',100+n*1000,1100+n*1000,f'P{n}')
        text+=part('FLANGE',3100,3200,'F2',ends=('BW','FL'))
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'L.pcf';p.write_text(text,encoding='utf-8')
            return load_sources(p,jobs=1)

    def test_flanged_equipment_anchors_use_first_actual_welds(self):
        data=self.load();model,rules=compile_source(data)
        reqs=[r for r in rules.requirements if r.rule=='S-F031']
        self.assertEqual(len(reqs),1)
        req=reqs[0];facts=data['equipment_first_weld_requirements']
        self.assertEqual(set(req.ends),{f['weld_index'] for f in facts})
        self.assertTrue(all(model.points[i] not in [(0.,0.,0.),(3200.,0.,0.)] for i in req.ends))
        state=np.ones(model.n,dtype=bool);state[list(req.ends)]=False
        self.assertIsNotNone(req.evaluate(state))  # Endpoint F does not replace an internal repair cut.
        self.assertTrue(req.choices)
        state[req.choices[0][0]]=False
        self.assertIsNone(req.evaluate(state))  # Share an existing internal eligible F.
        state[:]=False
        self.assertIsNone(req.evaluate(state))

    def test_different_devices_do_not_create_SF031(self):
        _,rules=compile_source(self.load('OTHER/N2'))
        self.assertFalse(any(r.rule=='S-F031' for r in rules.requirements))

    def test_duplicates_do_not_create_duplicate_paths(self):
        data=self.load();data['equipment_first_weld_requirements']*=2
        _,rules=compile_source(data)
        self.assertEqual(sum(r.rule=='S-F031' for r in rules.requirements),1)

    def test_source_mode_does_not_fall_back_to_raw_coordinate_equipment(self):
        data=self.load();data['equipment_first_weld_requirements']=[]
        _,rules=compile_source(data)
        self.assertFalse(any(r.rule=='S-F031' for r in rules.requirements))

    def test_identity_mismatch_is_rejected_before_building_paths(self):
        data=self.load();data['equipment_first_weld_requirements'][0]['weld_point']=(9.,9.,9.)
        with self.assertRaisesRegex(ValueError,'身份不一致'):compile_source(data)

    def test_unknown_device_and_conflicting_owners_are_audited(self):
        data=self.load();model,_=compile_source(data)
        facts=deepcopy(data['equipment_first_weld_requirements'])
        conflict=deepcopy(facts[0]);conflict['device_id']='OTHER';facts.append(conflict)
        paths,audit=equipment_interface_paths(model,facts)
        self.assertFalse(paths)
        self.assertTrue(any(r['status']=='first_weld_device_identity_conflict' for r in audit))
        for f in facts:f.update(device_id='',connection_reference='unknown')
        paths,audit=equipment_interface_paths(model,facts)
        self.assertFalse(paths);self.assertTrue(all(r['status']=='device_identity_missing' for r in audit))

    def test_source_assembly_links_bridge_disconnected_weld_graph(self):
        data=self.load();model,_=compile_source(data)
        facts=data['equipment_first_weld_requirements'];a,b=sorted(f['weld_index'] for f in facts)
        # Replace the graph with two disconnected halves, then join using a source assembly fact.
        mid=next(i for i in range(model.n) if i not in (a,b))
        model.adjacency=tuple(frozenset({mid}) if i==a else frozenset({a}) if i==mid else frozenset() for i in range(model.n))
        paths,audit=equipment_interface_paths(model,facts)
        self.assertFalse(paths);self.assertTrue(any(r['status']=='path_not_connected' for r in audit))
        model.source_context['assembly_links']=[dict(weld_a=mid,weld_b=b,axis=[1,0,0])]
        paths,_=equipment_interface_paths(model,facts)
        self.assertEqual(paths[0]['path'],(a,mid,b))

    def test_TEE_STUB_proves_path_without_changing_welds_or_transport_graph(self):
        data=self.load_stub_loop();before=deepcopy(data)
        model,rules=compile_source(data);adjacency=model.adjacency
        paths,audit=equipment_interface_paths(model,data['equipment_first_weld_requirements'])
        self.assertEqual(len(paths),1);self.assertEqual(len(paths[0]['branch_links']),2)
        self.assertEqual(sum(r['status']=='branch_link_confirmed' for r in audit),2)
        self.assertEqual(data,before);self.assertEqual(model.adjacency,adjacency)
        self.assertFalse(model.shortest_path(*paths[0]['ends'],set(range(model.n))))
        self.assertEqual(sum(r.rule=='S-F031' for r in rules.requirements),1)

    def test_TEE_STUB_does_not_guess_between_coincident_hosts(self):
        from dataclasses import replace
        model,_=compile_source(self.load_stub_loop())
        host=next(k for k in model.source_parts if k[1]=='HOST');copy=(host[0],'COPY')
        model.source_parts[copy]=deepcopy(model.source_parts[host])
        model.parts[copy]=replace(model.parts[host],key=copy)
        edges,audit=source_branch_links(model)
        self.assertFalse(edges)
        self.assertTrue(all(r['status']=='branch_marker_binding_unconfirmed' for r in audit))

    def test_TEE_STUB_requires_existing_branch_weld_and_center_on_host(self):
        model,_=compile_source(self.load_stub_loop())
        for c in model.source_parts.values():
            if c['kind']=='branch_marker':
                for p in c['dimension_evidence']['points']:
                    if p['role']=='CENTRE-POINT':p['point']=[900,0,500]
        self.assertFalse(source_branch_links(model)[0])
        model,_=compile_source(self.load_stub_loop())
        for c in model.source_parts.values():
            if c['kind']=='branch_marker':
                for p in c['dimension_evidence']['points']:
                    if p['role']=='BRANCH1-POINT':p['point']=[299,0,500]
        self.assertFalse(source_branch_links(model)[0])


if __name__=='__main__':unittest.main()
