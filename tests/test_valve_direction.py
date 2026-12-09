from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import json

import numpy as np
import pandas as pd

from test_source_input import HEADER, part, compile_source
from prefab_engine.source_input import load_sources
from prefab_engine.valve_direction import valve_direction
from prefab_engine.solver import Solver
from prefab_engine.policy import Policy
from prefab_engine.source_run import run_source


def valve_fact(skey='VBFL', description='BALL VALVE', attributes=None):
    return dict(kind='valve', skey=skey, description=description, attributes=attributes or {})


def assembly(description='CHECK VALVE', skey='VCFL', attribute='    DIRECTION U 45 N\n', zero_gasket=False):
    g1 = 2100 if zero_gasket else 2103
    return (HEADER + part('FLANGE', 900, 1000, 'F0') + part('PIPE', 1000, 2000, 'P1')
        + part('FLANGE', 2000, 2100, 'F1', ends=('BW', 'FL'))
        + part('GASKET', 2100, g1, 'G1', ends=('FL', 'FL'))
        + part('VALVE', g1, 2303, 'V', description=description, skey=skey, ends=('FL', 'FL'))
        + attribute + part('GASKET', 2303, 2306, 'G2', ends=('FL', 'FL'))
        + part('FLANGE', 2306, 2406, 'F2', ends=('FL', 'BW'))
        + part('PIPE', 2406, 3406, 'P2') + part('FLANGE', 3406, 3506, 'F3'))


class ValveDirectionTests(unittest.TestCase):
    def load(self, text, suffix='.pcf'):
        with TemporaryDirectory() as folder:
            path = Path(folder)/('L'+suffix)
            path.write_text(text, encoding='utf-8')
            return load_sources(path, jobs=1)

    def test_type_flow_and_primary_spindle_directions_do_not_trigger(self):
        for skey in ('VCFL', 'CK**', 'VGFL', 'ARFL', 'VXFL', 'VBFL', 'VTFL', 'VV**', 'VYFL'):
            result = valve_direction(valve_fact(skey, '止回阀 CHECK VALVE GLOBE VALVE'))
            self.assertFalse(result['evidence'])
            self.assertEqual(result['status'], 'unknown')
        for primary in ('UP', 'DOWN', 'NORTH', 'SOUTH', 'EAST', 'WEST'):
            result = valve_direction(valve_fact(attributes={'SPINDLE-DIRECTION': primary, 'DIRECTION': primary}))
            self.assertEqual(result['status'], 'primary_direction')
            self.assertFalse(result['evidence'])
        for flow in ('0', '1', '2'):
            self.assertFalse(valve_direction(valve_fact(attributes={'FLOW': flow}))['evidence'])

    def test_only_explicit_spindle_angle_syntax_triggers(self):
        for value in ('S 40 E', 'N 30.1 W', 'U .1 E', 'U 45 N', 'UP 45 DEG NORTH',
                      'UP 45° NORTH', 'HOR 124.7 DEG VOR -72.1 DEG', 'U 0 E'):
            result = valve_direction(valve_fact(attributes={'SPINDLE-DIRECTION': 'UP', 'DIRECTION': value}))
            self.assertEqual(result['status'], 'confirmed', value)
            self.assertEqual([e['value'] for e in result['evidence']], [value])
        self.assertTrue(valve_direction(valve_fact(attributes={'SPINDLE-DIRECTION': 'U 45 N'}))['evidence'])

    def test_handle_angles_are_ignored_while_spindle_angle_is_retained(self):
        for value in ('UP$ORIENT HANDLE N 45 E', 'ORIENT HANDLE S 25 W',
                      'UP ORIENT HANDLE N 45 E', 'UNKNOWN$ORIENT HANDLE U 45 N'):
            self.assertFalse(valve_direction(valve_fact(attributes={'DIRECTION': value}))['evidence'], value)
        result = valve_direction(valve_fact(attributes={'DIRECTION': 'S 25 W$ORIENT HANDLE UP'}))
        self.assertEqual(result['evidence'][0]['value'], 'S 25 W')

    def test_missing_opaque_vectors_and_malformed_angles_are_unknown_not_field(self):
        for value in (None, '', 'UNKNOWN', '0', '1', '2', '1,1,0', 'N ? E', 'UP 45',
                      'S 45 S', 'U 45 D', 'HOR 20 DEG', 'HOR NAN DEG VOR 20 DEG', 'INSTALL AT 45 DEG'):
            result = valve_direction(valve_fact(attributes={'DIRECTION': value}))
            self.assertEqual(result['status'], 'unknown', value)
            self.assertFalse(result['evidence'], value)
        result = valve_direction(valve_fact(attributes={'SPINDLE-DIRECTION': 'UP', 'DIRECTION': 'OPAQUE 45'}))
        self.assertEqual(result['status'], 'unknown')
        self.assertFalse(result['evidence'])
        self.assertFalse(valve_direction(valve_fact(attributes={'INSTALLATION-ORIENTATION': 'U 45 N'}))['evidence'])

    def test_valve_bidirectional_flow_does_not_change_spindle_angle_requirement(self):
        self.assertFalse(valve_direction(valve_fact('VCFL', 'BIDIRECTIONAL VALVE'))['evidence'])
        self.assertTrue(valve_direction(valve_fact('VCFL', 'BIDIRECTIONAL VALVE', {'DIRECTION': 'U 45 N'}))['evidence'])

    def test_both_flange_welds_are_fixed_and_outer_pipe_welds_are_not(self):
        data = self.load(assembly())
        model, rules = compile_source(data)
        targets = {i for i, causes in rules.hard.items() if any(c['rule']=='S-F037' for c in causes)}
        self.assertEqual(targets, {1, 2})
        self.assertEqual({f['flange'][1] for f in data['valve_flange_requirements']}, {'F1', 'F2'})
        state = Solver(model, rules, Policy()).solve().state
        self.assertFalse(np.any(state[list(targets)]))
        self.assertTrue(state[0] and state[3])
        self.assertEqual(len(model.components(np.ones(4, dtype=bool), range(4))), 2)

    def test_unknown_ball_valve_is_not_treated_as_directional(self):
        data = self.load(assembly('BALL VALVE', 'VBFL', attribute=''))
        self.assertFalse(data['valve_flange_requirements'])
        self.assertEqual(data['valve_direction_audit'][0]['direction_status'], 'unknown')
        data = self.load(assembly('BALL VALVE', 'VBFL', '    SPINDLE-DIRECTION UP\n'))
        self.assertFalse(data['valve_flange_requirements'])
        self.assertEqual(data['valve_direction_audit'][0]['direction_status'], 'primary_direction')
        data = self.load(assembly('BALL VALVE', 'VBFL', '    DIRECTION U .6 E\n'))
        self.assertEqual(len(data['valve_flange_requirements']), 2)

    def test_unknown_and_handle_only_do_not_create_SF037_even_with_check_valve_type(self):
        for attribute in ('', '    DIRECTION UNKNOWN\n', '    DIRECTION UP$ORIENT HANDLE N 45 E\n',
                          '    SPINDLE-DIRECTION SOUTH\n    DIRECTION MALFORMED 45\n'):
            data = self.load(assembly(attribute=attribute))
            _, rules = compile_source(data)
            self.assertFalse(data['valve_flange_requirements'])
            self.assertFalse(any(c['rule']=='S-F037' for causes in rules.hard.values() for c in causes))

    def test_old_broad_direction_facts_cannot_trigger_the_narrowed_rule(self):
        data = self.load(assembly())
        for fact in data['valve_flange_requirements']:
            fact['direction_basis'] = [dict(kind='installation_orientation', field='SPINDLE-DIRECTION', value='UP'),
                                       dict(kind='directional_valve_type', field='SKEY', value='VCFL')]
        _, rules = compile_source(data)
        self.assertFalse(any(c['rule']=='S-F037' for causes in rules.hard.values() for c in causes))

    def test_zero_thickness_gasket_and_direct_valve_flange_face_are_supported(self):
        self.assertEqual(len(self.load(assembly(zero_gasket=True))['valve_flange_requirements']), 2)
        text = assembly().replace(part('GASKET', 2100, 2103, 'G1', ends=('FL', 'FL')), '')
        text = text.replace('END-POINT 2103 0 0 100 FL', 'END-POINT 2100 0 0 100 FL')
        self.assertEqual(len(self.load(text)['valve_flange_requirements']), 2)

    def test_angle_valve_does_not_depend_on_collinear_adjustment_links(self):
        text = assembly('SAFETY VALVE', 'ARFL')
        # Rotate the outlet-side chain by 90 degrees about the valve inlet.
        text = text.replace('VALVE\n', 'VALVE-ANGLE\n')
        for x in (2303, 2306, 2406, 3406, 3506):
            text = text.replace(f'{x} 0 0 100', f'2103 {x-2103} 0 100')
        data = self.load(text)
        self.assertFalse(data['assembly_links'])
        self.assertEqual(len(data['valve_flange_requirements']), 2)

    def test_missing_or_ambiguous_chain_is_reported_not_distance_paired(self):
        text = assembly().replace(part('GASKET', 2303, 2306, 'G2', ends=('FL', 'FL')), '')
        data = self.load(text)
        self.assertEqual(len(data['valve_flange_requirements']), 1)
        self.assertTrue(any(w['kind']=='directional_valve_flange_unconfirmed' for w in data['warnings']))
        text = assembly()+part('FLANGE', 2303, 2500, 'EXTRA', ends=('FL', 'BW'))
        data = self.load(text)
        self.assertLess(len(data['valve_flange_requirements']), 2)

    def test_blind_flange_without_weld_is_not_reported_as_missing_weld_data(self):
        text = assembly().replace(part('PIPE', 2406, 3406, 'P2'), '').replace(part('FLANGE', 3406, 3506, 'F3'), '')
        text = text.replace(part('FLANGE', 2306, 2406, 'F2', ends=('FL', 'BW')),
                            part('FLANGE-BLIND', 2306, 2406, 'F2', description='BLIND FLANGE', skey='FLBL', ends=('FL', 'FL')))
        data = self.load(text)
        self.assertEqual(len(data['valve_flange_requirements']), 1)
        self.assertEqual(data['valve_direction_audit'][0]['ports'][1]['status'], 'blind_flange_no_weld')
        self.assertFalse(any(w['kind']=='directional_valve_flange_unconfirmed' for w in data['warnings']))

    def test_idf_type_and_skey_without_spindle_direction_do_not_trigger(self):
        text = ('-6 IDF-L\n'
            '100 100000 0 0 200000 0 0 64 1 0 0 PIPE 0 0\n'
            '105 200000 0 0 210000 0 0 64 2 0 0 FLWN 0 0\n'
            '110 210000 0 0 210300 0 0 64 3 0 0 GASK 0 0\n'
            '130 210300 0 0 230300 0 0 64 4 0 0 VCFL 0 0\n'
            '110 230300 0 0 230600 0 0 64 3 0 0 GASK 0 0\n'
            '105 230600 0 0 240600 0 0 64 2 0 0 FLWN 0 0\n'
            '100 240600 0 0 340600 0 0 64 1 0 0 PIPE 0 0\n'
            '-20 P\n-21 PIPE\n-20 F\n-21 FLANGE\n-20 G\n-21 GASKET\n-20 V\n-21 OPAQUE\n')
        data = self.load(text, '.idf')
        self.assertFalse(data['valve_flange_requirements'])
        self.assertEqual(data['valve_direction_audit'][0]['direction_status'], 'unknown')

    def test_multiple_units_remap_target_indices_and_export_evidence(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for unit in ('A', 'B'):
                path = root/'input'/unit/'L.pcf'
                path.parent.mkdir(parents=True)
                path.write_text(assembly(), encoding='utf-8')
            report = run_source(root/'input', root/'output', Path(__file__).resolve().parents[1]/'policy.json', jobs=1)
            self.assertTrue(report['implemented_constraints_passed'])
            frame = pd.read_excel(root/'output/result-运行后.xlsx')
            self.assertEqual(frame['焊点类型'].tolist(), ['S', 'F', 'F', 'S']*2)
            with pd.ExcelFile(root/'output/result-运行后.xlsx') as book:
                self.assertEqual(len(pd.read_excel(book, '方向阀法兰现场口')), 4)
                self.assertEqual(len(pd.read_excel(book, '阀门方向及法兰核查')), 2)
            for path in (root/'output/units').glob('*/validation.json'):
                validation = json.loads(path.read_text(encoding='utf-8'))
                self.assertTrue(validation['implemented_constraints_passed'])


if __name__ == '__main__':
    unittest.main()
