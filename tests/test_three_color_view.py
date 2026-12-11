from pathlib import Path
import sys,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from coloring.color_model import REVIEW_COLORS,weld_spool_map,spool_color
from coloring.color_correspondence import prefab_spool

def row(state='S',spool='R1',point='1000,2000,3000'):
    return dict(单元号='U',管线号='L',焊点类型=state,管段编号=spool,焊点位置=point)

class ThreeColorViewTests(unittest.TestCase):
    def test_parity_colors_and_conflicts_are_other_gray(self):
        self.assertEqual(len(set(REVIEW_COLORS.values())),4)
        self.assertEqual(REVIEW_COLORS['UNMATCHED'],REVIEW_COLORS['AMBIGUOUS'])
        self.assertEqual(REVIEW_COLORS['F'],REVIEW_COLORS['INSTALL'])

    def test_current_numeric_and_legacy_letter_spools(self):
        for group in ('U/R0001','U/A','U/AB'):
            self.assertEqual(spool_color(group),REVIEW_COLORS['ODD'])
        for group in ('U/R0002','U/B','U/AA'):
            self.assertEqual(spool_color(group),REVIEW_COLORS['EVEN'])
        self.assertEqual(spool_color('U/unknown-1'),REVIEW_COLORS['UNMATCHED'])

    def test_field_boundary_is_not_added_to_prefab_selection(self):
        result=weld_spool_map([row(),row('F','R2','4000,0,0')])
        self.assertEqual(result,{'L\t1000,2000,3000':'U/R1'})
        self.assertEqual(prefab_spool(row()),'U/R1')

    def test_ambiguous_coordinate_does_not_choose_arbitrary_spool(self):
        self.assertEqual(weld_spool_map([row(),row(spool='R2')]),{})

if __name__=='__main__':unittest.main()
