"""Source TEE-STUB connectivity used only by the S-F031 path graph.

No weld binding, material, S/F, transport graph or source projection is changed.
"""
from collections import defaultdict
from itertools import combinations
import math
import numpy as np


def source_branch_links(model):
    context=model.source_context or {};provenance=context.get('weld_provenance',[])
    markers=[(k,c) for k,c in model.source_parts.items() if c['kind']=='branch_marker'
             and c.get('source_type')=='TEE-STUB']
    if not markers:return {},[]
    pipes=defaultdict(list);welds=defaultdict(list)
    def files(c):return {s['file'] for s in c.get('source_records',[])}|({c['source_file']} if c.get('source_file') else set())
    for key,c in model.source_parts.items():
        if c['kind']=='pipe' and key in model.parts:
            # Do not infer local pipe ownership from a cross-drawing merged span.
            owned=files(c)
            if len(owned)==1:pipes[(key[0],next(iter(owned)))].append((key,c))
    for i,w in enumerate(provenance):
        owned={s['file'] for s in w.get('source_records',[])}
        owned|={ref.rsplit(':',1)[0] for ref in w.get('refs',[])}
        for file in owned:welds[(w['unit'],w['line'],file)].append((i,w))

    def on_segment(p,a,b):
        a=np.array(a);v=np.array(b)-a;length=float(np.linalg.norm(v))
        if length<=.02:return False
        axis=v/length;offset=np.array(p)-a;along=float(np.dot(offset,axis))
        return -.02<=along<=length+.02 and np.linalg.norm(offset-along*axis)<=.02

    grouped=defaultdict(list);audit=[]
    for key,c in markers:
        record=dict(unit=key[0],line=c['line'],source_file=c['source_file'],
                    source_line=c['source_line'],marker=key[1])
        points=c.get('dimension_evidence',{}).get('points',[])
        centers={tuple(p['point']) for p in points if p['role']=='CENTRE-POINT'}
        branches={tuple(p['point']) for p in points if p['role']=='BRANCH1-POINT'}
        if len(centers)!=1 or len(branches)!=1:
            audit.append(dict(record,status='branch_marker_points_unconfirmed'));continue
        center,branch=next(iter(centers)),next(iter(branches))
        record.update(center=center,branch=branch)
        candidates=[]
        for i,w in welds[(key[0],c['line'],c['source_file'])]:
            if not any(math.dist(branch,p)<=.02 for p in w.get('connection_points') or [w['point']]):continue
            # A real source material on the branch side must own this weld.
            if any(any(math.dist(branch,p['point'])<=.02 for p in model.source_parts.get(tuple(m),{}).get('ports',[]))
                   for m in w['materials']):candidates.append(i)
        hosts=[]
        for host,h in pipes[(key[0],c['source_file'])]:
            if h['line']!=c['line']:continue
            endpoints={tuple(p['point']) for p in h['ports'] if p['role']=='END-POINT'}
            if len(endpoints)!=2:continue
            a,b=sorted(endpoints)
            if (on_segment(center,a,b) and not on_segment(branch,a,b)
                    and all(on_segment(p,a,b) for p in h['geometry'])):hosts.append(host)
        if len(set(candidates))!=1 or len(hosts)!=1:
            audit.append(dict(record,status='branch_marker_binding_unconfirmed',
                              weld_candidates=sorted(set(candidates)),host_candidates=hosts));continue
        i=candidates[0];host=hosts[0]
        if any(model.scope[j]!=(key[0],c['line']) for j in model.parts[host].welds):
            audit.append(dict(record,status='branch_marker_host_scope_conflict'));continue
        evidence=dict(record,status='branch_link_confirmed',weld_index=i,host=host[1])
        audit.append(evidence);grouped[host].append(evidence)

    edges={}
    for host,records in grouped.items():
        members=set(model.parts[host].welds)|{r['weld_index'] for r in records}
        for a,b in combinations(sorted(members),2):
            if b not in model.adjacency[a]:edges[(a,b)]=records
    return edges,audit
