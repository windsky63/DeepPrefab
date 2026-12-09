import unittest
import numpy as np
import pandas as pd
from test_engine import chain,compiled
from prefab_engine.policy import Policy
from prefab_engine.topology import Topology
from prefab_engine.rules import CompiledRules


def host_frame():
    frame=chain(3)
    frame['材料唯一码1']=['FA','P','P']
    frame['材料唯一码2']=['P','FB','O']
    frame['描述1']=['FLANGE','PIPE','PIPE']
    frame['描述2']=['PIPE','FLANGE','WELDOLET']
    frame['单位1']=['个','米','米'];frame['单位2']=['米','个','个']
    frame['数量1']=[1.,1.,1.];frame['数量2']=[1.,1.,1.]
    frame['焊点位置']=['0,0,0','1000,100,10','500,50,5']
    frame['公称直径']=[100.,100.,25.]
    frame['焊接类型']=['bw','bw','olet']
    return frame


class SlopeHostTapTests(unittest.TestCase):
    def slope_fields(self,rules):
        return {i for i,causes in rules.hard.items() if any(c['rule']=='S-F006' for c in causes)}

    def test_host_tap_no_longer_skips_both_main_ends(self):
        _,rules,_=compiled(host_frame())
        self.assertEqual(self.slope_fields(rules),{0,1})

    def test_equal_bore_host_tap_and_multiple_taps_are_excluded_by_connection_type(self):
        frame=host_frame();frame.loc[2,'公称直径']=100.
        extra=frame.iloc[[2]].copy();extra['材料唯一码2']='O2';extra['焊点编号']='extra';extra['焊点位置']='700,70,7'
        _,rules,_=compiled(pd.concat([frame,extra],ignore_index=True))
        self.assertEqual(self.slope_fields(rules),{0,1})

    def test_branch_pipe_normal_outlet_end_is_not_discarded(self):
        frame=host_frame();frame.loc[1,'描述2']='WELDOLET';frame.loc[1,'焊接类型']='sw'
        _,rules,_=compiled(frame)
        self.assertEqual(self.slope_fields(rules),{0,1})

    def test_horizontal_and_below_tolerance_hosts_do_not_trigger_slope(self):
        frame=host_frame();frame.loc[1,'焊点位置']='1000,100,0'
        _,rules,_=compiled(frame);self.assertFalse(self.slope_fields(rules))
        frame.loc[1,'焊点位置']='1000,100,0.001'
        _,rules,_=compiled(frame);self.assertFalse(self.slope_fields(rules))

    def test_ambiguous_extra_connection_is_reported_instead_of_guessed(self):
        frame=host_frame();frame.loc[2,'描述2']='FLANGE'
        _,rules,_=compiled(frame)
        self.assertFalse(self.slope_fields(rules))
        self.assertTrue(any(w['kind']=='slope_pipe_main_ends_unconfirmed' for w in rules.warnings))

    def test_source_endpoints_do_not_replace_weld_coordinates(self):
        frame=host_frame()
        context=dict(components=[dict(unit='U',id='P',kind='pipe',length_m=1.,inline=True,
            ports=[dict(point=(0.,0.,0.)),dict(point=(1000.,0.,0.))])],
            weld_provenance=[dict(source_status='bound') for _ in range(3)])
        empty=(pd.DataFrame(columns=['设备法兰口坐标']),pd.DataFrame(columns=['管线号','设备位号','设备法兰口坐标']))
        for include in (True,False):
            model=Topology(frame,context)
            rules=CompiledRules(model,Policy(include_source_endpoints_in_geometry=include),empty)
            self.assertEqual(self.slope_fields(rules),{0,1})
