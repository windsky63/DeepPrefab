"""Evidence-based source-material to model-node correspondence; no S/F writes."""
from collections import Counter,defaultdict
from itertools import permutations,product
from pathlib import Path
import gzip,json,math,re

TOLERANCE_MM=.02

def norm(value):return str(value or '').replace(' ','').strip()
def point(value):
    try:
        result=tuple(float(x) for x in value) if isinstance(value,(list,tuple)) else tuple(float(x) for x in str(value).strip('() ').split(','))
        return result if len(result)==3 and all(math.isfinite(v) for v in result) else None
    except (TypeError,ValueError):return None
def rounded(value):
    p=point(value);return tuple(round(v) for v in p) if p is not None else None
def guid(value):
    match=re.search(r'(?i)[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}',str(value))
    return match.group().upper() if match else ''
def cell(p):return tuple(math.floor(v/TOLERANCE_MM) for v in p)
def prefab_spool(row):
    segment=norm(row.get('管段编号',''))
    if row['焊点类型']!='S' or not segment:return None
    scope=norm(row['单元号'])
    if re.fullmatch('[A-Za-z]+',segment) and norm(row.get('管线号','')):
        scope+='/'+norm(row['管线号'])
    return scope+'/'+segment


def build_correspondence(source,rows,index):
    parts={(c['unit'],c['id']):c for c in source['components']}
    nodes=index['components'];modelparts=defaultdict(list);codes={};stats=Counter()
    for node in nodes:modelparts[(norm(node['line']),norm(node['identifier']))].append(node)
    for key,items in modelparts.items():
        own={norm(n['code']) for n in items}
        if len(own)==1 and next(iter(own)):codes[key]=next(iter(own))
    positions=defaultdict(set);uid_index=defaultdict(set);stock=defaultdict(set)
    for key,c in parts.items():
        scope=(norm(c['line']),norm(c['code']))
        if guid(c['uid']):uid_index[(*scope,guid(c['uid']))].add(key)
        for p in c.get('geometry',[]):
            if point(p) is not None:positions[(*scope,cell(p))].add(key)
        if c.get('parent_source_uid'):stock[(c['unit'],c['parent_source_uid'],c['ref'])].add(key)
    local={};local_basis={};links=defaultdict(set);witness=defaultdict(set)
    for node in nodes:
        path=node['path'];scope=(norm(node['line']),norm(node['code']));candidates=set();basis=''
        direct={guid(v) for v in node.get('ucis',[]) if guid(v)}
        if direct:
            for value in direct:candidates.update(uid_index.get((*scope,value),()))
            basis='explicit_shared_UCI_and_material_code'
        p=point(node.get('point',''))
        geometry=set()
        if p is not None and scope[1]:
            grid=cell(p)
            nearby=set().union(*(positions.get((*scope,tuple(grid[i]+delta[i] for i in range(3))),set()) for delta in product((-1,0,1),repeat=3)))
            geometry={key for key in nearby if any(math.dist(p,q)<=TOLERANCE_MM for q in parts[key]['geometry'])}
        if not candidates and geometry:candidates=geometry;basis='line_code_and_exact_source_geometry_point'
        elif candidates and geometry and candidates&geometry:candidates &= geometry;basis+='with_exact_geometry'
        local[path]=candidates;local_basis[path]=basis
        m=(norm(node['line']),norm(node['identifier']))
        if candidates and len(modelparts[m])==1:links[m].update(candidates)
    modelweld=defaultdict(set);weld_names=defaultdict(set)
    for w in index['welds']:
        p=rounded(w['point'])
        if p is None:continue
        key=(norm(w['line']),p);modelweld[key].add((norm(w['side1']),norm(w['side2'])))
        weld_names[key].add(norm(w['identifier']))
    sourceweld=defaultdict(list)
    for w in source['weld_provenance']:
        if len(w['materials'])==2:sourceweld[(norm(w['line']),rounded(w['point']))].append(w)
    constraints=[]
    for key,values in sourceweld.items():
        if key not in modelweld:continue
        if len(values)!=1 or len(modelweld[key])!=1:stats['nonunique_weld_key_skipped']+=1;continue
        w=values[0];sides=[tuple(k) for k in w['materials']];mkeys=[(key[0],v) for v in next(iter(modelweld[key]))]
        if any(m not in codes for m in mkeys):stats['model_side_code_missing_or_conflicting']+=1;continue
        options=[]
        for order in permutations((0,1)):
            if all(norm(parts[sides[n]]['code'])==codes[mkeys[order[n]]] for n in (0,1)):
                options.append([(sides[n],mkeys[order[n]]) for n in (0,1)])
        if options:constraints.append((key,w['index'],options))
        else:stats['shared_weld_material_codes_differ']+=1
    for weldkey,i,options in constraints:
        if len(options)==1:
            for s,m in options[0]:links[m].add(s);witness[(s,m)].update(weld_names[weldkey])
    rounds=0
    while True:
        rounds+=1;added=0
        for weldkey,i,options in constraints:
            if len(options)<2:continue
            valid=[option for option in options if all(not links.get(m) or {parts[k]['uid'] for k in links[m]}=={parts[s]['uid']} for s,m in option)]
            if len(valid)==1:
                for s,m in valid[0]:
                    if s not in links[m]:links[m].add(s);added+=1
                    witness[(s,m)].update(weld_names[weldkey])
        if not added:break
        if rounds>len(constraints)+1:raise RuntimeError('Identity propagation did not terminate')
    groups=defaultdict(set)
    for row in rows:
        value=prefab_spool(row) or 'INSTALL'
        for side in (1,2):groups[(str(row['单元号']),str(row[f'材料唯一码{side}']))].add(value)
    install_kinds={'gasket','bolt','valve','instrument'}
    def classify(keys):
        if not keys:return 'UNMATCHED','no_verified_correspondence',keys
        physical={parts[k]['uid'] for k in keys}
        if len(physical)!=1:return 'AMBIGUOUS','conflicting_source_identities',keys
        families={(parts[k]['unit'],parts[k].get('parent_source_uid'),parts[k].get('ref')) for k in keys}
        if len(keys)>1 and not (len(families)==1 and all(parts[k].get('parent_source_uid') for k in keys)):
            return 'AMBIGUOUS','source_geometry_variants_not_resolved',keys
        expanded=set(keys)
        for key in keys:
            c=parts[key]
            if c.get('parent_source_uid'):expanded.update(stock[(c['unit'],c['parent_source_uid'],c['ref'])])
        piece_states=set()
        for key in expanded:
            own=groups[key];spools=own-{'INSTALL'}
            if len(spools)>1:return 'AMBIGUOUS','material_in_multiple_prefab_spools',expanded
            if spools:piece_states.add(next(iter(spools)))
            elif 'INSTALL' in own or parts[key]['kind'] in install_kinds or parts[key].get('manufactured_fixed'):
                piece_states.add('INSTALL')
            else:return 'UNMATCHED','source_material_has_no_confirmed_color_state',expanded
        if len(piece_states)!=1:return 'AMBIGUOUS','one_model_item_spans_differently_classified_stock_pieces',expanded
        return next(iter(piece_states)),'confirmed',expanded
    mapped={};signatures={};audit=[];counts=Counter();reasons=Counter()
    for node in nodes:
        m=(norm(node['line']),norm(node['identifier']));path=node['path'];own=local[path];network=links.get(m,set());basis=local_basis[path]
        if len(modelparts[m])==1:
            candidates=network|own
            if network:basis=(basis+';' if basis else '')+'shared_weld_sides_exact_code_and_propagation'
        else:
            # Reused model numbers are not unique identifiers. Require per-node geometry.
            candidates=own
            if candidates and network and candidates&network:candidates &= network
            if not candidates:
                mapped[path]='AMBIGUOUS' if network else 'UNMATCHED';signatures[path]=m[0]+'\t'+m[1]
                reason='duplicate_model_number_without_unique_node_evidence';counts[mapped[path]]+=1;reasons[reason]+=1
                audit.append(dict(path=path,line=m[0],model_identifier=m[1],group=mapped[path],reason=reason,source_ids=[]));continue
        group,reason,expanded=classify(candidates);mapped[path]=group;signatures[path]=m[0]+'\t'+m[1]
        counts['PREFAB' if group not in ('INSTALL','UNMATCHED','AMBIGUOUS') else group]+=1;reasons[reason]+=1
        audit.append(dict(path=path,line=m[0],model_identifier=m[1],group=group,reason=reason,basis=basis,
            source_ids=sorted(k[1] for k in expanded),source_ucis=sorted({parts[k]['uid'] for k in expanded})))
    return mapped,signatures,dict(component_nodes=len(nodes),component_states=dict(counts),reasons=dict(reasons),
        usable_shared_weld_constraints=len(constraints),crosscheck_counts=dict(stats),propagation_rounds=rounds,
        geometry_tolerance_mm=TOLERANCE_MM,matching_uses_material_code_alone=False,algorithm_changed=False),audit


def main():
    import argparse
    import pandas as pd
    p=argparse.ArgumentParser();p.add_argument('--table',type=Path,required=True);p.add_argument('--source',type=Path,required=True)
    p.add_argument('--inventory',type=Path,required=True);p.add_argument('--plan',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    with gzip.open(args.source,'rt',encoding='utf-8') as f:source=json.load(f)
    frame=pd.read_excel(args.table);rows=frame.where(pd.notna(frame),None).to_dict('records')
    index=json.loads(args.inventory.read_text(encoding='utf-8-sig'))
    mapped,signatures,report,audit=build_correspondence(source,rows,index)
    plan=json.loads(args.plan.read_text(encoding='utf-8'));plan['node_materials']=mapped;plan['node_signatures']=signatures
    for group in set(mapped.values()):
        if group not in plan['colors']:
            if __package__:
                from .color_model import spool_color
            else:
                from color_model import spool_color
            plan['colors'][group]=','.join(map(str,spool_color(group)))
    args.plan.write_text(json.dumps(plan,ensure_ascii=False),encoding='utf-8')
    report['source_sha256']=__import__('hashlib').sha256(args.source.read_bytes()).hexdigest()
    (args.output/'material_correspondence_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    (args.output/'material_correspondence.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding='utf-8')
    pd.DataFrame(audit).to_csv(args.output/'material_correspondence.csv',index=False,encoding='utf-8-sig')
    print('Material correspondence:',json.dumps(report['component_states']),flush=True)

if __name__=='__main__':main()
