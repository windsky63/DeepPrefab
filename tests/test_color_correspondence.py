from pathlib import Path
import sys,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from coloring.color_correspondence import build_correspondence

UID1='{0001388C-0000-0000-22B4-F672A669F236}'
UID2='{00013885-0000-0000-1219-63DBC56AA5E4}'

def component(identifier,uid=UID1,code='PIP',geometry=(),kind='pipe',**extra):
    return dict(unit='U',id=identifier,uid=uid,line='L',code=code,geometry=geometry,kind=kind,ref='file:1',**extra)
def node(identifier='MODEL-1',path='0/1',code='PIP',point='',**extra):
    return dict(path=path,line='L',identifier=identifier,code=code,point=point,**extra)
def row(identifier,state='S',spool='R1'):
    return dict(单元号='U',材料唯一码1=identifier,材料唯一码2='-',焊点类型=state,管段编号=spool)
def run(parts,rows,nodes,welds=(),sourcewelds=()):
    return build_correspondence(dict(components=parts,weld_provenance=list(sourcewelds)),rows,dict(components=nodes,welds=list(welds)))

class ColorCorrespondenceTests(unittest.TestCase):
    def test_explicit_uci_is_normalized_and_not_compared_to_model_number(self):
        mapped,_,_,_=run([component('SOURCE')],[row('SOURCE')],[node(ucis=[UID1.strip('{}').lower()])])
        self.assertEqual(mapped['0/1'],'U/R1')

    def test_material_code_alone_is_not_an_identity(self):
        mapped,_,_,_=run([component('SOURCE')],[row('SOURCE')],[node()])
        self.assertEqual(mapped['0/1'],'UNMATCHED')

    def test_exact_geometry_uses_code_and_never_nearest_candidate(self):
        parts=[component('SOURCE',geometry=[(0,0,0)])]
        mapped,_,_,_=run(parts,[row('SOURCE')],[node(point='0.01,0,0'),node('OTHER','0/2',point='0.03,0,0'),node('WRONG','0/3',code='OTHER',point='0,0,0')])
        self.assertEqual(mapped,{'0/1':'U/R1','0/2':'UNMATCHED','0/3':'UNMATCHED'})

    def test_shared_weld_sides_resolve_different_identifier_systems(self):
        parts=[component('P'),component('F',UID2,'FLG')]
        modelnodes=[node('OLD-P'),node('OLD-F','0/2','FLG')]
        sw=[dict(index=0,line='L',point=(1,2,3),materials=[('U','P'),('U','F')])]
        mw=[dict(line='L',point='1,2,3',identifier='FW-1',side1='OLD-F',side2='OLD-P')]
        mapped,_,_,_=run(parts,[row('P'),row('F','F')],modelnodes,mw,sw)
        self.assertEqual(mapped,{'0/1':'U/R1','0/2':'INSTALL'})

    def test_two_same_code_candidates_are_conflicting_not_arbitrarily_chosen(self):
        parts=[component('A',geometry=[(0,0,0)]),component('B',UID2,geometry=[(0,0,0)])]
        mapped,_,_,_=run(parts,[row('A'),row('B')],[node(point='0,0,0')])
        self.assertEqual(mapped['0/1'],'AMBIGUOUS')

    def test_same_code_pipe_pair_is_resolved_from_verified_neighbour(self):
        uid3='{00013885-0000-0000-5702-E482926A6D41}'
        parts=[component('A'),component('B',UID2),component('F',uid3,'FLG')]
        nodes=[node('OLD-A'),node('OLD-B','0/2'),node('OLD-F','0/3','FLG')]
        sw=[dict(index=0,line='L',point=(0,0,0),materials=[('U','A'),('U','F')]),
            dict(index=1,line='L',point=(1,0,0),materials=[('U','A'),('U','B')])]
        mw=[dict(line='L',point='0,0,0',identifier='FW-1',side1='OLD-F',side2='OLD-A'),
            dict(line='L',point='1,0,0',identifier='FW-2',side1='OLD-B',side2='OLD-A')]
        mapped,_,_,_=run(parts,[row('A'),row('B','S','R2'),row('F','F')],nodes,mw,sw)
        self.assertEqual(mapped,{'0/1':'U/R1','0/2':'U/R2','0/3':'INSTALL'})

    def test_shared_coordinate_with_different_material_code_is_rejected(self):
        parts=[component('P'),component('F',UID2,'FLG')]
        nodes=[node('OLD-P',code='DIFFERENT'),node('OLD-F','0/2','FLG')]
        sw=[dict(index=0,line='L',point=(1,2,3),materials=[('U','P'),('U','F')])]
        mw=[dict(line='L',point='1,2,3',identifier='FW-1',side1='OLD-P',side2='OLD-F')]
        mapped,_,_,_=run(parts,[row('P'),row('F')],nodes,mw,sw)
        self.assertEqual(set(mapped.values()),{'UNMATCHED'})

    def test_boundary_field_weld_does_not_turn_a_prefab_material_red(self):
        mapped,_,_,_=run([component('P',geometry=[(0,0,0)])],[row('P'),row('P','F')],[node(point='0,0,0')])
        self.assertEqual(mapped['0/1'],'U/R1')

    def test_stock_piece_other_spool_is_not_hidden_by_a_single_anchor(self):
        parts=[component('P1',geometry=[(0,0,0),(12,0,0)],parent_source_uid=UID1),component('P2',geometry=[(12,0,0),(15,0,0)],parent_source_uid=UID1)]
        mapped,_,_,audit=run(parts,[row('P1'),row('P2','S','R2')],[node(point='0,0,0')])
        self.assertEqual(mapped['0/1'],'AMBIGUOUS');self.assertIn('P2',audit[0]['source_ids'])

    def test_unique_flanged_installation_material_can_be_red_without_weld_rows(self):
        mapped,_,_,_=run([component('V',geometry=[(0,0,0)],kind='valve')],[],[node(point='0,0,0')])
        self.assertEqual(mapped['0/1'],'INSTALL')

    def test_reused_model_number_requires_node_specific_evidence(self):
        parts=[component('P'),component('F',UID2,'FLG')]
        nodes=[node('OLD-P'),node('OLD-P','0/3'),node('OLD-F','0/2','FLG')]
        sw=[dict(index=0,line='L',point=(1,2,3),materials=[('U','P'),('U','F')])]
        mw=[dict(line='L',point='1,2,3',identifier='FW-1',side1='OLD-P',side2='OLD-F')]
        mapped,_,_,_=run(parts,[row('P'),row('F','F')],nodes,mw,sw)
        self.assertEqual(mapped['0/1'],'AMBIGUOUS');self.assertEqual(mapped['0/3'],'AMBIGUOUS')

if __name__=='__main__':unittest.main()
