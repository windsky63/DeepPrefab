"""Resolve the first actual weld from each equipment face using source ports."""
from collections import defaultdict
from itertools import product
import math

TOLERANCE_MM = .02
TRAVERSABLE = {'gasket','flange','valve','instrument','pipe','elbow','reducer',
               'concentric_reducer','eccentric_reducer','coupling'}
IGNORED = {'bolt','support','branch_marker'}


def equipment_first_welds(materials, interfaces, provenance):
    """No nearest weld search, no synthetic welds, no crossing a known weld.

    Each step must have one source-connected continuation in the same unit
    and source pipeline. Branches, coincident material copies and unknown
    intermediate component kinds are audited rather than arbitrarily chosen.
    """
    def cell(p):return tuple(math.floor(v/TOLERANCE_MM) for v in p)
    ports=defaultdict(list);welds=defaultdict(list)
    for key,c in materials.items():
        if c['kind'] in IGNORED:continue
        for port in c['ports']:ports[(key[0],cell(port['point']))].append((key,port['point']))
    for i,w in enumerate(provenance):
        for p in w.get('connection_points') or [w['point']]:
            welds[(w['unit'],cell(p))].append((i,p))
    def nearby(index,unit,p):
        at=cell(p);result=set()
        for delta in product((-1,0,1),repeat=3):
            for key,q in index.get((unit,tuple(at[j]+delta[j] for j in range(3))),()):
                if math.dist(p,q)<=TOLERANCE_MM:result.add(key)
        return result
    facts=[];audit=[];warnings=[]
    def parser_chain_first_weld(interface,initial):
        """Use the preserved raw IDF chain if viewer normalization lost a port.

        Match every visited source position to existing weld provenance in
        source order. Never jump directly to the final flange or make a weld.
        """
        anchor=interface.get('parser_anchor',{})
        chain=anchor.get('path_ports',[])
        if anchor.get('basis') not in ('idf_flange_sequence','idf_direct_connection','idf_source_weld') or not chain:
            return None
        position=initial;ordered=[]
        for item in chain:
            if math.dist(position,item['entry'])>TOLERANCE_MM:return None
            ordered.append(item['entry']);ordered.append(item['exit']);position=item['exit']
        if anchor['basis'] in ('idf_direct_connection','idf_source_weld'):
            ordered=ordered[:1]  # The direct first port itself must be a real weld.
        source_lines={item['source_line'] for item in chain}
        def has_source_side(i):
            for key in provenance[i]['materials']:
                c=materials[tuple(key)]
                sources=c.get('source_records',[])+[dict(file=c['source_file'],line=c['source_line'])]
                if any(s['file']==interface['source_file'] and s['line'] in source_lines for s in sources):return True
            return False
        for point in ordered:
            candidates={i for i in nearby(welds,interface['unit'],point) if has_source_side(i)}
            if not candidates:continue
            if len(candidates)!=1:return None
            i=next(iter(candidates))
            if provenance[i]['line']!=interface['line']:return None
            return i
        return None
    for interface in interfaces:
        if interface['source_type']!='END-CONNECTION-EQUIPMENT':continue
        unit,line=interface['unit'],interface['line'];source_file=interface['source_file']
        def owned(key):
            c=materials[key]
            return c['line']==line or source_file in {s['file'] for s in c.get('source_records',[])} or c['source_file']==source_file
        for initial in interface['points']:
            record=dict(unit=unit,line=line,source_file=source_file,
                connection_reference=interface['attributes'].get('CONNECTION-REFERENCE',''),
                device_id=interface['attributes'].get('DEVICE-ID',''),
                nozzle_id=interface['attributes'].get('NOZZLE-ID',''),
                interface_point=initial,status='unconfirmed',materials=[])
            audit.append(record);position=initial;previous=None;seen=set();path=[]
            while True:
                candidates=nearby(welds,unit,position)
                # A prior material fixes which side of a gap-spanning WELD
                # is being approached. At the device face, require ownership
                # of an actual source material at that same connection point.
                side={previous} if previous is not None else {k for k in nearby(ports,unit,position) if owned(k)}
                candidates={i for i in candidates if side & {tuple(k) for k in provenance[i]['materials']}}
                if any(provenance[i]['line']!=line for i in candidates):
                    record['status']='first_weld_pipeline_conflict';break
                if candidates:
                    if len(candidates)!=1:
                        record['status']='first_weld_not_unique';break
                    i=next(iter(candidates));record.update(status='confirmed',weld_index=i,
                        weld_point=provenance[i]['point'],materials=[list(k) for k in path])
                    facts.append(dict(record,source='source_ports_first_weld'))
                    break
                choices={k for k in nearby(ports,unit,position) if owned(k) and k!=previous}
                zero_gaskets={k for k in choices if materials[k]['kind']=='gasket'
                    and len({tuple(p['point']) for p in materials[k]['ports']})==1}
                if len(choices)==2 and len(zero_gaskets)==1 and not zero_gaskets & seen:
                    choices=zero_gaskets
                if len(choices)!=1:
                    record['status']='connection_missing' if not choices else 'connection_ambiguous';break
                current=next(iter(choices))
                if current in seen:
                    record['status']='cyclic_connection';break
                seen.add(current);path.append(current);record['materials']=[list(k) for k in path]
                component=materials[current]
                # A source MISC-COMPONENT with two explicit flanged faces and
                # no weld is a confirmed pass-through (e.g. spacer/OPEN item),
                # even when its business description is not recognized.
                flanged_misc=(component['kind']=='other' and component['source_type']=='MISC-COMPONENT'
                    and not component['welds'] and len(component['ports'])==2
                    and all(p['end_type'].startswith('FL') for p in component['ports']))
                if component['kind'] not in TRAVERSABLE and not flanged_misc:
                    record['status']='unsupported_intermediate_kind';break
                distinct=list({tuple(p['point']) for p in component['ports']})
                # A zero-thickness gasket is traversed at the same point.
                if component['kind']=='gasket' and len(distinct)==1:
                    previous=current;continue
                incoming=[p for p in distinct if math.dist(p,position)<=TOLERANCE_MM]
                if len(distinct)!=2 or len(incoming)!=1:
                    record['status']='component_ports_not_unique';break
                position=next(p for p in distinct if p!=incoming[0]);previous=current
            if record['status']!='confirmed':
                i=parser_chain_first_weld(interface,initial)
                if i is not None:
                    record.update(port_trace_status=record['status'],status='confirmed',weld_index=i,
                        weld_point=provenance[i]['point'],parser_basis=interface['parser_anchor']['basis'],
                        parser_path=interface['parser_anchor']['path_ports'])
                    facts.append(dict(record,source='source_ports_first_weld'))
            if record['status']!='confirmed':
                warnings.append(dict(kind='equipment_first_weld_unconfirmed',**record))
    return facts,audit,warnings
