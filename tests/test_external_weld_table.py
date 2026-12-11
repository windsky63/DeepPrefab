import sys
from pathlib import Path
import unittest
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prefab_engine.external_weld_table import enrich_frame
from prefab_engine.output_labels import label_frame, letter_label


class ExternalTableTests(unittest.TestCase):
    def frame(self):
        return pd.DataFrame([dict(单元号='213单元',管线号='L',焊点编号='W1',焊点位置='0,0,0',
            焊点类型='S',公称直径=50,材料唯一码1='source-a',材料唯一码2='source-b',
            元件1坐标='0,0,10',元件2坐标='0,0,20',壁厚系列1=None,壁厚系列2=None,材质1=None,材质2=None)])

    def external(self):
        return pd.DataFrame([dict(单元号=213,管线号='L',焊点编号='S-01',焊点位置='0,0,0',公称直径=50,
            材料唯一码1='business-b',材料唯一码2='business-a',元件1坐标='0,0,20',元件2坐标='0,0,10',
            壁厚系列1='S-80',壁厚系列2='S-40',材质1='B',材质2='A',管路等级='P',热处理='PWHT',管道级别='II')])

    def test_reverse_sides_and_identity(self):
        source = self.frame()
        output, audit, _ = enrich_frame(source, self.external())
        self.assertEqual(output.at[0,'材料唯一码1'], 'business-a')
        self.assertEqual(output.at[0,'壁厚系列1'], 'S-40')
        self.assertEqual(output.at[0,'材质1'], 'A')
        self.assertEqual(output.at[0,'源材料唯一码1'], 'source-a')
        self.assertEqual(source.at[0,'焊点编号'], 'W1')
        self.assertEqual(output.at[0,'焊点编号'], 'S-01')
        self.assertEqual(output.at[0,'热处理'], 'PWHT')

    def test_duplicates_never_pick_nearest(self):
        external = pd.concat([self.external(), self.external()], ignore_index=True)
        external['描述1'],external['描述2']='B','A'
        source=self.frame();source['描述1'],source['描述2']='A','B'
        output, _, _ = enrich_frame(source, external)
        self.assertEqual(output.at[0,'外部匹配状态'], '匹配冲突')
        self.assertEqual(output.at[0,'焊点编号'], 'W1')
        output, _, _ = enrich_frame(pd.concat([source,source],ignore_index=True), external.iloc[:1])
        self.assertTrue(output['外部匹配状态'].eq('匹配冲突').all())

    def test_unconfirmed_sides_keep_raw_metadata(self):
        external = self.external().drop(columns=['元件1坐标','元件2坐标'])
        output, _, _ = enrich_frame(self.frame(), external)
        self.assertEqual(output.at[0,'材料唯一码1'], 'source-a')
        self.assertEqual(output.at[0,'外部材质1'], 'B')
        self.assertEqual(output.at[0,'外部材料侧状态'], '两侧对应未确认')

    def test_scope_tolerance_and_diameter(self):
        for field, value, status in [('管线号','OTHER','未匹配'),('单元号',214,'未匹配'),
                                     ('焊点位置','0.021,0,0','未匹配'),('公称直径',80,'口径冲突')]:
            external = self.external();external.at[0,field]=value
            output, _, _ = enrich_frame(self.frame(),external)
            self.assertEqual(output.at[0,'外部匹配状态'],status)

    def test_descriptions_disambiguate_shared_coordinate(self):
        source = self.frame()
        source['描述1'], source['描述2'] = 'PIPE A', 'ELBOW B'
        external = self.external()
        external['描述1'], external['描述2'] = 'elbow b', ' pipe a '
        wrong = external.copy()
        wrong['描述1'], wrong['描述2'] = 'PIPE C', 'TEE D'
        output, audit, _ = enrich_frame(source, pd.concat([external,wrong],ignore_index=True))
        self.assertEqual(output.at[0,'外部匹配状态'], '唯一匹配')
        self.assertEqual(output.at[0,'外部材料侧状态'], '反序')
        self.assertIn('两侧描述', audit.at[0,'匹配依据'])
        other_source=source.copy()
        other_source['描述1'],other_source['描述2']='PIPE C','TEE D'
        output, _, _=enrich_frame(pd.concat([source,other_source],ignore_index=True),
                                 pd.concat([external,wrong],ignore_index=True))
        self.assertTrue(output['外部匹配状态'].eq('唯一匹配').all())

    def test_identical_or_missing_descriptions_do_not_break_ties(self):
        source=self.frame();source['描述1'],source['描述2']='PIPE','PIPE'
        external=self.external();external['描述1'],external['描述2']='PIPE','PIPE'
        output, _, _=enrich_frame(source,pd.concat([external,external],ignore_index=True))
        self.assertEqual(output.at[0,'外部匹配状态'],'匹配冲突')
        source.at[0,'描述2']=None
        output, _, _=enrich_frame(source,pd.concat([external,external],ignore_index=True))
        self.assertEqual(output.at[0,'外部匹配状态'],'描述无法确认')

    def test_numbering_resets_per_line(self):
        rows=[]
        for line in ('L1','L2'):
            for n in range(28):
                row=self.frame().iloc[0].to_dict()
                row.update(管线号=line,材料唯一码1=f'a{n}',材料唯一码2=f'b{n}')
                rows.append(row)
        output=label_frame(pd.DataFrame(rows))
        self.assertEqual(output.loc[[0,25,26,27,28],'管段编号'].tolist(),['A','Z','AA','AB','A'])
        self.assertEqual(letter_label(703),'AAA')
        frame=self.frame();frame.at[0,'焊点类型']='F'
        self.assertTrue(pd.isna(label_frame(frame).at[0,'管段编号']))


if __name__ == '__main__':
    unittest.main()
