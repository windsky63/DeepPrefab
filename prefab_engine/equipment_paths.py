"""S-F031 paths anchored to identity-checked S-F010 first-weld facts."""
from collections import defaultdict, deque
from itertools import combinations
import math

from source_parsers.connections import reference_identity
from .equipment_path_branches import source_branch_links


def equipment_interface_paths(model, facts):
    """Keep source unit/pipeline boundaries; never join through the equipment.

    The caller has checked every fact against the current weld identity.
    Assembly links are source-confirmed connections, not proximity guesses.
    Multiple routes retain the existing shortest material-path semantics.
    """
    audit=[];paths=[];anchors=defaultdict(list);owners=defaultdict(set)
    for fact in facts:
        identity=reference_identity(fact.get('connection_reference',''))
        device=str(fact.get('device_id') or identity['device_id']).strip()
        record=dict(unit=fact['unit'],line=fact['line'],device=device,
                    reference=fact.get('connection_reference',''),
                    interface_point=fact['interface_point'],weld_index=fact['weld_index'])
        if not device or device.lower() in ('unknown','none','nan','-'):
            audit.append(dict(record,status='device_identity_missing'));continue
        anchors[(fact['unit'],fact['line'],device)].append(record)
        owners[(fact['unit'],fact['line'],fact['weld_index'])].add(device)

    adjacency=[set(items) for items in model.adjacency]
    branch_edges,branch_audit=source_branch_links(model)
    audit.extend(branch_audit)
    for a,b in branch_edges:
        adjacency[a].add(b);adjacency[b].add(a)
    for link in (model.source_context or {}).get('assembly_links',[]):
        a,b=link['weld_a'],link['weld_b']
        if not (0<=a<model.n and 0<=b<model.n) or model.scope[a]!=model.scope[b]:
            audit.append(dict(status='assembly_link_scope_conflict',ends=(a,b)));continue
        adjacency[a].add(b);adjacency[b].add(a)

    def shortest_path(start,end,allowed):
        pending=deque([start]);previous={start:None}
        while pending:
            i=pending.popleft()
            if i==end:
                route=[]
                while i is not None:route.append(i);i=previous[i]
                return tuple(reversed(route))
            for j in sorted(adjacency[i]):
                if j in allowed and j not in previous:previous[j]=i;pending.append(j)
        return ()

    for (unit,line,device),records in sorted(anchors.items()):
        unique={}
        for r in records:
            i=r['weld_index']
            if len(owners[(unit,line,i)])!=1:
                audit.append(dict(r,status='first_weld_device_identity_conflict'));continue
            unique[(i,tuple(r['interface_point']))]=r
        records=list(unique.values());seen=set()
        if len(records)<2:
            audit.append(dict(unit=unit,line=line,device=device,status='fewer_than_two_confirmed_interfaces',
                              anchors=sorted({r['weld_index'] for r in records})))
        for a,b in combinations(records,2):
            ends=tuple(sorted((a['weld_index'],b['weld_index'])))
            record=dict(unit=unit,line=line,device=device,ends=ends,
                        references=(a['reference'],b['reference']),
                        interface_points=(a['interface_point'],b['interface_point']))
            if ends[0]==ends[1]:
                audit.append(dict(record,status='interfaces_share_first_weld'));continue
            if math.dist(a['interface_point'],b['interface_point'])<=.02:
                audit.append(dict(record,status='same_interface_point'));continue
            if ends in seen:continue
            seen.add(ends)
            route=shortest_path(*ends,set(model.by_scope[(unit,line)]))
            if not route:
                audit.append(dict(record,status='path_not_connected'));continue
            candidates=tuple(i for i in route if i not in ends and any(
                model.kind(i,s)=='pipe' and model.side_part(i,s) is not None
                and model.side_part(i,s).length is not None for s in (1,2)))
            record.update(path=route,candidates=candidates,status='confirmed')
            used={r['marker']:r for a,b in zip(route,route[1:])
                  for r in branch_edges.get(tuple(sorted((a,b))),[])}
            if used:record['branch_links']=list(used.values())
            audit.append(record);paths.append(record)
    return paths,audit
