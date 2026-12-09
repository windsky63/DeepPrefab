from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from test_source_input import HEADER,part,compile_source
from prefab_engine.source_input import load_sources
from source_parsers import idf,pcf
from source_parsers.connections import reference_identity


def rec(code,a=(10000,10000,10000),b=(10300,10000,10000),flag='0',skey='NONE'):
    return f'{code} '+ ' '.join(map(str,(*a,*b)))+f' 100 1 0 {flag} {skey} 0 0\n'


def idf_chain():
    return ('-6 L\n-31 E-100/N1\n300 1 2 3 0 0 0 100 0 0 0 NONE 0 0\n'
        +rec(110)+rec(105,(10300,10000,10000),(20300,10000,10000),skey='FLWN')
        +rec(100,(20300,10000,10000),(120300,10000,10000))+'-20 END\n')


class ParserConnectionTests(unittest.TestCase):
    def test_idf_device_start_offset_and_link_continuation(self):
        text=idf_chain().replace('-20 END','-30 OTHER-\n-1 LINE\n-20 END')
        facts=idf.parse_connection_facts(text.splitlines())
        eq=facts['equipment_connections'][0]
        self.assertEqual(eq['device_id'],'E-100')
        self.assertEqual(eq['anchors'][0]['point'],[1203.,2100.,3100.])
        self.assertEqual(eq['anchors'][0]['interface_point'],[1100.,2100.,3100.])
        self.assertEqual(facts['pipeline_connections'][0]['connected_pipeline'],'OTHER-LINE')
        self.assertEqual(facts['pipeline_types'][0]['type'],'B')

    def test_idf_exact_record_codes_and_reference_continuation(self):
        text=idf_chain().replace('-31 E-100/N1','-310 bogus\n-317 bogus\n-31\tE-100/\n-1 N1')
        facts=idf.parse_connection_facts(text.splitlines())
        self.assertEqual(len(facts['equipment_connections']),1)
        self.assertEqual(facts['equipment_connections'][0]['reference'],'E-100/N1')

    def test_idf_reverse_connection_and_broken_pattern(self):
        text='-6 L\n'+rec(100,(10000,10000,10000),(110000,10000,10000))
        text+=rec(105,(110000,10000,10000),(120000,10000,10000),skey='FLWN')
        text+=rec(110,(120000,10000,10000),(120300,10000,10000))+'-31 E/N2\n-20 END\n'
        facts=idf.parse_connection_facts(text.splitlines())
        self.assertEqual(facts['equipment_connections'][0]['anchors'][0]['point'],[1100.,100.,100.])
        broken=text.replace(rec(110,(120000,10000,10000),(120300,10000,10000)),rec(110,(130000,10000,10000),(130300,10000,10000)))
        self.assertFalse(idf.parse_connection_facts(broken.splitlines())['equipment_connections'][0]['anchors'])

    def test_idf_nonbillable_and_multiline_metadata(self):
        text=idf_chain()+ '-6 L2\n'+rec(55,flag='1000000',skey='REBW')+'-31 E2/N2\n-20 END\n'
        facts=idf.parse_connection_facts(text.splitlines())
        self.assertEqual([e['pipeline'] for e in facts['equipment_connections']],['L','L2'])
        self.assertEqual(sum(r['kind']=='excluded_reducer' for r in facts['installation_points']),2)

    def test_idf_metadata_reaches_algorithm_and_model_merge(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'L.idf';p.write_text(idf_chain(),encoding='utf-8')
            model=idf.parse_idf(p)
            self.assertEqual(len(model['connectionFacts']['equipment_connections']),1)
            self.assertEqual(len(idf.merge_models([model],'X')['connectionFacts']['equipment_connections']),1)
            data=load_sources(p,jobs=1)
            self.assertTrue(data['equipment'])
            self.assertTrue(data['equipment_first_weld_requirements'])
            _,rules=compile_source(data)
            self.assertTrue(any(c['rule']=='S-F010' for cs in rules.hard.values() for c in cs))

    def test_pcf_flange_weld_coordinate_and_relations(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'L.pcf'
            text=HEADER+part('GASKET',0,3,'G',ends=('FL','FL'))
            text+=part('FLANGE',3,103,'F',ends=('FL','BW'))+part('PIPE',103,1103,'P')
            text+='END-CONNECTION-EQUIPMENT\n    CO-ORDS 0 0 0\n    CONNECTION-REFERENCE E-100/N1$4 in RFFE 300\n'
            text+='END-CONNECTION-PIPELINE\n    CO-ORDS 1103 0 0\n    CONNECTION-REFERENCE OTHER$DRAWING\n'
            p.write_text(text,encoding='utf-8')
            facts=pcf.parse_pcf(p)['connectionFacts']
            self.assertEqual(facts['equipment_connections'][0]['anchors'][0]['point'],(103.,0.,0.))
            self.assertEqual(facts['equipment_connections'][0]['device_id'],'E-100')
            self.assertEqual(facts['pipeline_connections'][0]['connected_pipeline'],'OTHER')
            self.assertEqual(facts['pipeline_types'][0]['type'],'B')

    def test_device_identity_does_not_truncate_equipment_numbers(self):
        self.assertEqual(reference_identity('E-403')['device_id'],'E-403')
        self.assertEqual(reference_identity('Copy-of-/E-403/N1$SPEC')['device_id'],'E-403')

    def test_pcf_coordinate_units_and_excluded_flange_metadata(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'L.pcf'
            text=HEADER.replace('UNITS-CO-ORDS MM','UNITS-CO-ORDS INCH')
            text+=part('GASKET',0,1,'G',ends=('FL','FL'))
            text+=part('FLANGE',1,2,'F',ends=('FL','BW'))+'    MATERIAL-LIST EXCLUDE\n'
            text+='END-CONNECTION-EQUIPMENT\n    CO-ORDS 0 0 0\n    CONNECTION-REFERENCE E/N1\n'
            p.write_text(text,encoding='utf-8')
            facts=pcf.parse_pcf(p)['connectionFacts']
            self.assertAlmostEqual(facts['equipment_connections'][0]['anchors'][0]['point'][0],50.8)
            self.assertTrue(any(x['kind']=='excluded_flange' for x in facts['installation_points']))

    def test_idf_source_weld_stops_chain(self):
        text='-6 L\n-31 E/N1\n'+rec(120)+rec(110)+rec(105,skey='FLWN')+'-20 END\n'
        # A middle interface searches backwards for a direct connection, but
        # an explicit weld in either direction must never be crossed.
        facts=idf.parse_connection_facts(text.splitlines())
        self.assertEqual(facts['equipment_connections'][0]['anchors'][0]['basis'],'idf_source_weld')

if __name__=='__main__':unittest.main()
