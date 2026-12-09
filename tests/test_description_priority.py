"""Material typing uses descriptions without confusing notes with material nouns."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from test_source_input import HEADER,part,compile_source
from prefab_engine.source_types import component_kind,type_evidence
from prefab_engine.materials import classify_description
from prefab_engine.source_input import load_sources


class DescriptionPriorityTests(unittest.TestCase):
    def test_IDF_eccentric_description_overrides_wrong_or_generic_SKEY(self):
        for skey in ('EPBW','RCBW','ELBW',''):
            self.assertEqual(component_kind('',[55],skey,'偏心异径短节;PBE;Sch80×Sch40')[0],'eccentric_reducer')
        self.assertEqual(component_kind('',[55],'REBW','同心异径短节;PBE')[0],'concentric_reducer')

    def test_PCF_description_precedes_physical_record_type_and_SKEY(self):
        self.assertEqual(component_kind('REDUCER-CONCENTRIC',(),'RCBW','ECCENTRIC REDUCER')[0],'eccentric_reducer')
        evidence=type_evidence('ELBOW',(),'ELBW','PIPE;SMLS;BE')
        self.assertEqual(evidence['material_kind'],'pipe')
        self.assertEqual(evidence['selected_kind'],'elbow')
        self.assertEqual(evidence['classification_status'],'material_description_geometry_pending')
        self.assertEqual(component_kind('INSTRUMENT',(),'INBW','PRESSURE SAFETY VALVE')[0],'valve')

    def test_specific_reducer_description_is_not_flattened(self):
        for text in ('偏心异径短节','ECC. REDUCER','RED ECC','REDUCER (RE)'):
            self.assertEqual(classify_description(text),'eccentric_reducer')
        self.assertEqual(classify_description('同心异径短节'),'concentric_reducer')

    def test_generic_reducer_can_use_SKEY_to_resolve_subtype(self):
        self.assertEqual(component_kind('',[55],'REBW','REDUCER')[0],'eccentric_reducer')
        self.assertEqual(component_kind('',[55],'RCBW','REDUCER')[0],'concentric_reducer')

    def test_SKEY_then_record_fallback_when_description_has_no_type(self):
        self.assertEqual(component_kind('MISC-COMPONENT',(),'ELBW','OPAQUE 008'),('elbow','skey_fallback'))
        self.assertEqual(component_kind('',[55],'EPBW','OPAQUE 008')[0],'reducer')
        self.assertEqual(component_kind('INSTRUMENT',(),'','PRESSURE TRANSMITTER WITH CAPILLARY')[0],'instrument')

    def test_structural_roles_do_not_become_materials_from_description(self):
        for source,description,kind in [('WELD','PIPE','weld'),('SUPPORT','PIPE SUPPORT','support'),
                                      ('TEE-STUB','TEE','branch_marker'),('GASKET','FLANGE GASKET','gasket'),
                                      ('BOLT','FLANGE BOLT','bolt')]:
            self.assertEqual(component_kind(source,(),'ELBW',description)[0],kind)

    def test_secondary_specs_and_installation_notes_do_not_replace_material_noun(self):
        self.assertEqual(classify_description('闸阀;CL900;PIPE 75mm;Sch160'),'valve')
        self.assertEqual(classify_description('仪表元件;参数化仪表阀;T型三通式'),'instrument')
        self.assertEqual(classify_description('REMOVAL SPOOL $BLIND FLANGE TO BE INSTALLED'),'other')
        self.assertEqual(classify_description('ORIFICE PLATE WITH FLANGE TAPS'),'instrument')
        self.assertEqual(classify_description('限流孔板;具体参数见限流孔板表'),'instrument')
        self.assertEqual(type_evidence('MISC-COMPONENT',(),'FTFL','阻火器;见工艺数据表')['classification_status'],'unconfirmed')
        self.assertEqual(classify_description('SMLS;BE;HG/T20553'),'pipe')

    def test_explicit_full_couplings_are_not_half_coupling_branch_outlets(self):
        self.assertEqual(classify_description('双头管箍;SW;CL6000'),'coupling')
        self.assertEqual(classify_description('FULL COUPLING;SW'),'coupling')
        self.assertEqual(classify_description('HALF COUPLING;SW'),'branch_outlet')

    def test_conflicts_are_preserved_as_evidence(self):
        evidence=type_evidence('REDUCER-CONCENTRIC',(),'RCBW','偏心异径管')
        self.assertTrue(evidence['source_conflict']);self.assertTrue(evidence['skey_conflict'])
        self.assertEqual(evidence['selected_kind'],'eccentric_reducer')
        self.assertFalse(type_evidence('',[55],'EPBW','偏心异径短节')['source_conflict'])

    def test_material_name_does_not_erase_bent_pipe_or_branch_geometry(self):
        for source,ids,description,role,material in [
            ('BEND',(),'PIPE, ISO 4427','elbow','pipe'),
            ('',[30],'管子;SMLS;BE','elbow','pipe'),
            ('',[45,46,47],'管子;SMLS;BE','tee','pipe'),
            ('OLET',(),'REGULAR BLOCK FLANGE;BRANCH PIPE 1 IN','branch_outlet','flange'),
            ('PIPE',(),'PUDDLE FLANGE WELDED$WITH PIPE (BY CIVIL)','pipe','flange'),
            ('PIPE-FIXED',(),'PUDDLE FLANGE WELDED$WITH PIPE','pipe','flange')]:
            evidence=type_evidence(source,ids,'',description)
            self.assertEqual(evidence['material_kind'],material)
            self.assertEqual(evidence['selected_kind'],role)
            self.assertEqual(evidence['classification_status'],'material_description_geometry_pending')

    def test_unconfirmed_material_cannot_gain_prefab_by_losing_an_instrument_match(self):
        text=HEADER+part('PIPE',0,1000,'P')
        text+=part('MISC-COMPONENT',1000,1100,'X',description='阻火器;见工艺数据表',skey='FTFL')
        text+=part('WELD',1000,1000,'W')
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'L.pcf';path.write_text(text,encoding='utf-8');data=load_sources(path,jobs=1)
        model,rules=compile_source(data)
        targets=[i for i in range(model.n) if any(k[1]=='X' for k in model.parts_by_weld[i])]
        self.assertTrue(targets)
        self.assertTrue(all(any(c['rule']=='S-F005' and '类型' in c['reason'] for c in rules.hard[i]) for i in targets))

    def test_source_ingestion_retains_type_evidence_and_warns_on_conflict(self):
        text=HEADER+part('PIPE',0,1000,'P1')
        text+=part('REDUCER-CONCENTRIC',1000,1200,'R',description='偏心异径短节',skey='RCBW')
        text+=part('PIPE',1200,2200,'P2')
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'L.pcf';path.write_text(text,encoding='utf-8')
            data=load_sources(path,jobs=1)
        reducer=next(c for c in data['components'] if c['id']=='R')
        self.assertEqual(reducer['kind'],'eccentric_reducer')
        self.assertEqual(reducer['type_evidence']['skey_kind'],'concentric_reducer')
        self.assertTrue(any(w['kind']=='material_type_conflict' for w in data['warnings']))
        model,_=compile_source(data)
        self.assertEqual(model.parts[(reducer['unit'],'R')].kind,'eccentric_reducer')


if __name__=='__main__':unittest.main()
