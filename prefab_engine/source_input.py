"""PCF/IDF -> typed material/port/joint facts and the internal weld projection.

Original welds are bound before missing joints are derived. The projection is
in memory; the primary input is never an Excel weld table.
"""
from collections import Counter,defaultdict
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import pandas as pd
import numpy as np

from source_parsers import pcf,idf
from .source_types import component_kind, type_evidence
from .valve_direction import valve_flange_facts
from .tee_ports import tee_port_identity
from .equipment_ports import equipment_first_welds


def xyz(values):
    if values is None:return None
    p=tuple(float(x) for x in values[:3])
    if len(p)!=3 or not all(math.isfinite(x) for x in p):raise ValueError('Invalid source coordinate')
    return p


def point_key(p):return tuple(round(float(x),3) for x in p)
def coordinate(p):return ','.join(f'{x:.6f}'.rstrip('0').rstrip('.') if x else '0' for x in p)
def source_hash(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def bore(size,meta):
    try:
        text=str(size).strip().strip('"');value=float(Fraction(text)) if '/' in text else float(text)
    except (TypeError,ValueError,ZeroDivisionError):return 0.
    if not math.isfinite(value) or value<=0:return 0.
    return idf.nps_to_dn(value) if str(meta.get('UNITS-BORE','')).upper() in ('INCH','INCHES','IN','INS') else value


def read_one(task):
    filename,relative,unit,line_attribute=task;path=Path(filename)
    records=[];hints=[];interfaces=[];warnings=[];sha=source_hash(path)
    if path.suffix.lower()=='.pcf':
        data=pcf.load_pcf_structure(path);meta=data['header_meta']
        coords_unit=str(meta.get('UNITS-CO-ORDS','')).upper()
        if coords_unit not in ('MM','MILLIMETER','MILLIMETERS','M','METER','METERS','IN','INCH','INCHES','INS'):
            raise ValueError(f'{relative}: missing or unsupported coordinate unit {coords_unit!r}')
        line=meta.get(line_attribute) or data['pipeline_ref']
        upper=pcf.parse_upper_components(data);materials=pcf.material_map(pcf.parse_materials_section(data))
        scale=pcf.coord_scale(meta)/100.
        for raw in upper:
            converted=pcf.pcf_component_to_viewer(raw,path,meta,materials) or {}
            source_type=raw['sourceType'];description=converted.get('materialDescription') or raw['description']
            code=converted.get('materialCode') or raw['itemCode'];skey=raw['skey']
            kind,basis=component_kind(source_type,(),skey,description,code)
            ports=[];geometry=[]
            for p in raw['points']:
                tokens=p['raw'].split()
                pos=xyz([float(v)*scale for v in tokens[1:4]])
                if pos is None:continue
                geometry.append(pos)
                if p['type'] in ('END-POINT','BRANCH1-POINT','BRANCH2-POINT','CO-ORDS') or (kind=='branch_outlet' and p['type']=='CENTRE-POINT'):
                    ports.append(dict(point=pos,dn=bore(p['size'],meta),end_type=p['endType'].upper(),role=p['type'],tap=p.get('tapConnection',False)))
            if kind=='weld':
                # A source WELD may explicitly span a fitting allowance/gap.
                # Both ends identify its two materials; the first is only the
                # display coordinate, not the complete connection definition.
                ports=list({(point_key(p['point']),p['dn']):p for p in ports}.values())
                if not ports:raise ValueError(f'{relative}:{raw["pcfLineNumber"]}: source WELD lacks coordinates')
            ref=f'{relative}:{raw["pcfLineNumber"]}'
            records.append(dict(unit=unit,line=line,drawing=data['pipeline_ref'],source_file=relative,
                ref=ref,local_id=f'{path.name}:{raw["pcfLineNumber"]}',source_line=raw['pcfLineNumber'],
                original_id=raw['componentIdentifier'],master=raw['masterComponentIdentifier'],
                uid=raw['normalizedUci'] or 'PCF:'+sha[:16]+':'+str(raw['pcfLineNumber']),
                source_type=source_type,kind=kind,type_basis=basis,skey=skey,code=code,description=description,
                ports=ports,geometry=geometry,attributes=raw['attributes'],outputs_material=pcf.component_outputs_material(raw),
                raw_line=None,manufactured_fixed=source_type=='PIPE-FIXED'))
            if kind == 'tee':
                records[-1]['tee_port_identity'] = tee_port_identity(ports, 'PCF')
            records[-1]['dimension_evidence']=dict(format='PCF',points=[dict(role=p['type'],
                point=xyz([float(v)*scale for v in p['raw'].split()[1:4]])) for p in raw['points']])
            records[-1]['type_evidence']=type_evidence(source_type,(),skey,description,code)
            records[-1]['material_kind']=records[-1]['type_evidence']['material_kind']
        # Existing geometry normalization supplies branch/opening joint hints only;
        # its explicit and automatic WELD objects are never counted as input rows.
        model=pcf.parse_pcf(path)
        for w in model['components']:
            if w.get('generated') and w.get('type')=='weld':
                hints.append(dict(unit=unit,line=line,point=tuple(v/100. for v in w['start']),dn=float(w.get('spec') or 0),
                    local_refs=[(relative,i) for i in w.get('connectedComponentIds',[])],weld_type=w.get('weldType','bw'),source_file=relative))
        connection_facts=model['connectionFacts']
        identities={r['source_line']:r for r in connection_facts['equipment_connections']}
        for raw in connection_facts['interfaces']:
            attributes=dict(raw['attributes']);identity=identities.get(raw['source_line'])
            if identity:attributes.update({'DEVICE-ID':identity['device_id'],'NOZZLE-ID':identity['nozzle_id']})
            interfaces.append(dict(unit=unit,line=line,source_type=raw['source_type'],points=raw['points'],
                attributes=attributes,source_file=relative,source_line=raw['source_line']))
    else:
        source_lines=idf.read_text(path).splitlines()
        starts=[n for n,s in enumerate(source_lines) if s.lstrip().startswith('-6 ')]
        if len(starts)>1:
            with TemporaryDirectory() as temporary:
                split=idf.split_multi_pipeline_idf(path,Path(temporary))
                models=[]
                for n,entry in enumerate(split['files']):
                    model=idf.parse_idf(Path(entry['path']))
                    for c in model['components']:
                        c['originalSourceLine']=c.get('lineNumber',0)+starts[n]-starts[0]
                    models.append(model)
                model=idf.merge_models(models,path.stem)
        else:model=idf.parse_idf(path)
        line=model['pipelineName']
        connection_facts=idf.parse_connection_facts(source_lines) if len(starts)>1 else model['connectionFacts']
        for eq in connection_facts['equipment_connections']:
            for anchor in eq['anchors']:
                interfaces.append(dict(unit=unit,line=eq['pipeline'],source_type='END-CONNECTION-EQUIPMENT',
                    points=[anchor['interface_point']],attributes={'CONNECTION-REFERENCE':eq['reference'],
                        'DEVICE-ID':eq['device_id'],'NOZZLE-ID':eq['nozzle_id']},source_file=relative,
                    source_line=eq['source_line'],parser_anchor=anchor))
        for c in model['components']:
            if c.get('generated'):
                hints.append(dict(unit=unit,line=c.get('weldOwnerPipelineName') or c.get('pipelineName') or line,point=tuple(v/100. for v in c['start']),dn=float(c.get('spec') or 0),
                    local_refs=[(relative,i) for i in c.get('connectedComponentIds',[])],weld_type=c.get('weldType','bw'),source_file=relative))
                continue
            ids=c.get('identifiers') or [c['identifier']]
            kind,basis=component_kind('',ids,c.get('skey',''),c.get('materialDescription',''),c.get('materialCode',''))
            if c.get('type')=='olet-marker':continue
            segments=c.get('segments') or ([dict(start=c['start'],end=c['end'])] if c.get('start') is not None and c.get('end') is not None else [])
            points=Counter(tuple(v/100. for v in s[k]) for s in segments for k in ('start','end'))
            ends=[p for p,n in points.items() if n==1]
            if not ends and c.get('start') is not None:ends=[tuple(v/100. for v in c['start'])]
            original_line=c.get('originalSourceLine',c['lineNumber']);own_line=c.get('pipelineName') or line
            ref=f'{relative}:{original_line}'
            records.append(dict(unit=unit,line=own_line,drawing=own_line,source_file=relative,ref=ref,local_id=c['id'],
                source_line=original_line,original_id=str(c.get('weldNo','')) if kind=='weld' else '',master='',
                uid='IDF:'+sha[:16]+':'+str(original_line),source_type='IDF:'+','.join(map(str,ids)),kind=kind,type_basis=basis,
                skey=c.get('skey',''),code=c.get('materialCode',''),description=c.get('materialDescription',''),
                ports=[dict(point=p,dn=float(c.get('spec') or 0),end_type='',role='END-POINT',tap=False) for p in ends],
                geometry=list(points) or ends,attributes={},outputs_material=not c.get('noMaterialFlag',False),
                raw_line=c.get('raw'),manufactured_fixed=101 in ids))
            records[-1]['dimension_evidence']=dict(format='IDF',segments=[dict(start=tuple(v/100. for v in s['start']),
                end=tuple(v/100. for v in s['end']),identifier=s.get('identifier')) for s in segments])
            records[-1]['type_evidence']=type_evidence('',ids,c.get('skey',''),c.get('materialDescription',''),c.get('materialCode',''))
            records[-1]['material_kind']=records[-1]['type_evidence']['material_kind']
            # Keep unrecognized source SKEYs (e.g. PB+D) and auxiliary fields
            # as evidence. Do not invent a bend angle or radius from two ends.
            if c.get('raw'):
                fields=idf.parse_idf_component_line(c['raw'])
                records[-1]['type_evidence']['raw_skey']=fields[11] if len(fields)>11 else ''
                records[-1]['dimension_evidence']['raw_auxiliary_fields']=fields[12:14]
            if kind == 'tee':
                source_segments = [dict(identifier=s['identifier'],
                    start=tuple(v/100. for v in s['start']), end=tuple(v/100. for v in s['end']),
                    source_line=s.get('lineNumber')) for s in segments if 'identifier' in s]
                records[-1]['tee_source_segments'] = source_segments
                records[-1]['tee_port_identity'] = tee_port_identity(records[-1]['ports'], 'IDF', source_segments)
    for record in records:
        evidence=record['type_evidence']
        if evidence['source_conflict'] or evidence['skey_conflict']:
            warnings.append(dict(kind='material_type_conflict',unit=unit,source_file=relative,
                                 source_line=record['source_line'],description=record['description'],
                                 skey=record['skey'],evidence=evidence))
    warnings.extend(dict(kind='parser_connection_unconfirmed',unit=unit,source_file=relative,**w) for w in connection_facts['warnings'])
    return dict(records=records,hints=hints,interfaces=interfaces,warnings=warnings,
        connection_facts=dict(unit=unit,source_file=relative,**connection_facts),
        manifest=dict(file=relative,sha256=sha,bytes=path.stat().st_size,unit=unit,line=line,format=path.suffix.lower()[1:]))


def load_sources(input_path,jobs=4,line_attribute='ATTRIBUTE136',stock_cs_m=12.,stock_ss_m=6.):
    if jobs<1 or any(not math.isfinite(n) or n<=0 for n in (stock_cs_m,stock_ss_m)):
        raise ValueError('Worker count and stock lengths must be positive finite values')
    path=Path(input_path).resolve()
    files=[path] if path.is_file() else sorted(p for p in path.rglob('*') if p.is_file() and p.suffix.lower() in ('.pcf','.idf'))
    if not files or any(p.suffix.lower() not in ('.pcf','.idf') for p in files):raise ValueError('Input must be PCF/IDF source files or a directory')
    root=path.parent if path.is_file() else path
    tasks=[(str(p),str(p.relative_to(root)),p.relative_to(root).parts[0] if len(p.relative_to(root).parts)>1 else root.name,line_attribute) for p in files]
    results=[]
    if jobs>1 and len(tasks)>1:
        with ProcessPoolExecutor(max_workers=min(jobs,len(tasks))) as pool:
            for n,result in enumerate(pool.map(read_one,tasks,chunksize=8),1):
                results.append(result)
                if n%200==0:print(f'SOURCE parsed {n}/{len(tasks)}',flush=True)
    else:results=[read_one(task) for task in tasks]
    return normalize_sources(results,stock_cs_m,stock_ss_m)


def normalize_sources(results,stock_cs_m=12.,stock_ss_m=6.):
    from .io import COLUMNS
    warnings=[];components={};raw_welds={};aliases={};original_ids=defaultdict(list);hints=[];interfaces=[];manifest=[];connection_facts=[]
    for result in results:
        if result.get('connection_facts'):connection_facts.append(result['connection_facts'])
        manifest.append(result['manifest']);hints.extend(result['hints']);interfaces.extend(result['interfaces']);warnings.extend(result['warnings'])
        for r in result['records']:
            signature=tuple(sorted((point_key(p['point']),p['dn']) for p in r['ports']))
            identity=(r['unit'],r['uid'],signature)
            collection=raw_welds if r['kind']=='weld' else components
            if identity in collection:
                own=collection[identity];own['refs'].append(r['ref'])
                if r['kind'] == 'tee' and own.get('tee_port_identity') != r.get('tee_port_identity'):
                    own['tee_port_identity'] = dict(status='unconfirmed', reason='duplicate_source_tee_roles_conflict')
                own['source_records'].append(dict(file=r['source_file'],line=r['source_line'],id=r['original_id'],attributes=r['attributes']))
                if r['outputs_material'] and not own['outputs_material']:
                    own.update({k:r[k] for k in ('code','description','line','outputs_material')})
            else:
                collection[identity]=dict(r,refs=[r['ref']],source_records=[dict(file=r['source_file'],line=r['source_line'],id=r['original_id'],attributes=r['attributes'])])
            aliases[(r['source_file'],r['local_id'])]=identity
            original_ids[(r['source_file'],r['original_id'])].append(identity)
    # One source pipe UCI may be expressed as several consecutive geometry
    # records. Merge only a connected collinear union, never unrelated copies.
    groups=defaultdict(list)
    for identity,c in components.items():groups[(c['unit'],c['uid'])].append(identity)
    redirected={}
    for key,identities in groups.items():
        if len(identities)<2:continue
        entries=[components[k] for k in identities]
        if any(c['kind']!='pipe' or c['manufactured_fixed'] for c in entries):continue
        ends=[[p for p in c['ports'] if p['role']=='END-POINT'] for c in entries]
        if any(len(p)!=2 for p in ends):continue
        origin=np.array(ends[0][0]['point']);axis=np.array(ends[0][1]['point'])-origin;norm=np.linalg.norm(axis)
        if norm<.01:continue
        axis/=norm;intervals=[];valid=True
        for ports in ends:
            points=np.array([p['point'] for p in ports])-origin;t=points@axis
            if np.max(np.linalg.norm(points-np.outer(t,axis),axis=1))>.02:valid=False;break
            intervals.append(tuple(sorted(map(float,t))))
        if not valid:continue
        intervals.sort();finish=intervals[0][1]
        for a,b in intervals[1:]:
            if a>finish+.02:valid=False;break
            finish=max(finish,b)
        if not valid:continue
        representative=max(entries,key=lambda c:(c['outputs_material'],len(c['description'])))
        # Projection is only for ordering/continuity. Keep the actual outer
        # source endpoints; projecting them would move rounded source geometry
        # and break an otherwise exact match to an original WELD coordinate.
        outer=sorted(((float(np.dot(np.array(p['point'])-origin,axis)),p) for ports in ends for p in ports),key=lambda item:item[0])
        merged=deepcopy(representative);merged['ports']=[deepcopy(outer[0][1]),deepcopy(outer[-1][1])]
        merged['geometry']=[p['point'] for p in merged['ports']]
        merged['refs']=[r for c in entries for r in c['refs']];merged['source_records']=[r for c in entries for r in c['source_records']]
        signature=tuple(sorted((point_key(p['point']),p['dn']) for p in merged['ports']));identity=(key[0],key[1],signature)
        for old in identities:redirected[old]=identity;del components[old]
        components[identity]=merged
    aliases={k:redirected.get(v,v) for k,v in aliases.items()}
    original_ids={k:list(dict.fromkeys(redirected.get(v,v) for v in values)) for k,values in original_ids.items()}
    material_by_identity={};by_uid=defaultdict(list)
    for identity,c in components.items():by_uid[identity[:2]].append(identity)
    for identity,c in components.items():
        c['id']=c['uid']+('~'+hashlib.sha256(repr(identity[2]).encode()).hexdigest()[:8] if len(by_uid[identity[:2]])>1 else '')
        c['key']=(c['unit'],c['id']);c['welds']=[]
        c['inline']=c['kind'] in ('pipe','flange','reducer','eccentric_reducer','concentric_reducer','valve','instrument','coupling') and not any(t in c['source_type'] for t in ('ANGLE','RETURN','OFFSET')) and len({point_key(p['point']) for p in c['ports'] if p['role']=='END-POINT'})==2
        endpoints=[p for p in c['ports'] if p['role']=='END-POINT']
        c['length_m']=math.dist(endpoints[0]['point'],endpoints[1]['point'])/1000. if c['kind']=='pipe' and len(endpoints)==2 else None
        c['dn']=max((p['dn'] for p in c['ports']),default=0.)
        material_by_identity[identity]=c
    warnings.extend(dict(kind='source_uci_geometry_variants',unit=k[0],uci=k[1],variants=len(v)) for k,v in by_uid.items() if len(v)>1)
    # Stock joints are explicit derivations, separate from source WELD records.
    materials={};pieces={};stock_joints=[]
    for identity,c in material_by_identity.items():
        length=c['length_m']
        stainless=bool(re.search(r'\b(?:A312|TP304L?|TP316L?|SS304L?|SS316L?)\b|不锈',c['description'],re.I))
        limit=stock_ss_m if stainless else stock_cs_m
        count=math.ceil(length/limit-1e-9) if c['kind']=='pipe' and length and not c['manufactured_fixed'] and limit>0 else 1
        if count<=1:
            materials[c['key']]=c;pieces[identity]=[c];continue
        ends=[p for p in c['ports'] if p['role']=='END-POINT'];a=np.array(ends[0]['point']);b=np.array(ends[1]['point']);axis=(b-a)/np.linalg.norm(b-a)
        cuts=[0.]+[limit*k for k in range(1,count)]+[length];entries=[]
        if len(cuts)>2 and cuts[-1]-cuts[-2]<.2:
            # Avoid a tiny final fabricated stub while keeping every piece <= stock length.
            cuts[-2]=cuts[-1]-.2
        for n,(start,end) in enumerate(zip(cuts,cuts[1:]),1):
            own=deepcopy(c);own['id']=c['id']+f'@P{n:04d}';own['key']=(c['unit'],own['id']);own['length_m']=end-start
            own['ports']=[dict(ends[0],point=ends[0]['point'] if n==1 else tuple(a+axis*start*1000)),
                dict(ends[1],point=ends[1]['point'] if n==count else tuple(a+axis*end*1000))]
            own['geometry']=[p['point'] for p in own['ports']];own['parent_source_uid']=c['uid']
            materials[own['key']]=own;entries.append(own)
        pieces[identity]=entries
        for n in range(len(entries)-1):stock_joints.append(dict(unit=c['unit'],line=c['line'],point=entries[n]['ports'][1]['point'],dn=c['dn'],
            pair=[entries[n]['key'],entries[n+1]['key']],origin='stock_split',refs=c['refs'],source_uid=c['uid'],weld_type='bw'))

    def at_point(identity,p):
        own=pieces.get(identity,[])
        if own and own[0]['kind'] in ('branch_marker','support'):return []
        if len(own)<=1:
            if not own:return []
            c=own[0]
            if any(math.dist(port['point'],p)<=.02 for port in c['ports']):return [c['key']]
            if c['kind']=='pipe' and c['length_m']:
                endpoints=[port['point'] for port in c['ports'] if port['role']=='END-POINT']
                if len(endpoints)==2:
                    a,b=map(np.array,endpoints);axis=b-a;length=np.linalg.norm(axis);axis/=length;t=float(np.dot(np.array(p)-a,axis))
                    if -.02<=t<=length+.02 and np.linalg.norm(np.array(p)-a-t*axis)<=.02:return [c['key']]
            return []
        close=[c['key'] for c in own if any(math.dist(port['point'],p)<=.02 for port in c['ports'])]
        if close:return close
        a=np.array(own[0]['ports'][0]['point']);axis=np.array(own[-1]['ports'][1]['point'])-a;distance=np.linalg.norm(axis);axis/=distance
        if np.linalg.norm(np.array(p)-a-np.dot(np.array(p)-a,axis)*axis)>.02:return []
        t=float(np.dot(np.array(p)-a,axis))/1000.;acc=0.
        for c in own:
            if acc-.001<=t<=acc+c['length_m']+.001:return [c['key']]
            acc+=c['length_m']
        return []

    node_parts=defaultdict(set);node_ports=defaultdict(list)
    for key,c in materials.items():
        if c['kind'] in ('branch_marker','support'):continue
        for port in c['ports']:
            node=(c['unit'],point_key(port['point']))
            node_parts[node].add(key);node_ports[node].append((key,port))

    hint_by_point=defaultdict(list);hint_by_position=defaultdict(list)
    for hint in hints:
        pair={key for ref in hint['local_refs'] for key in at_point(aliases.get(tuple(ref)),hint['point'])}
        if len(pair)==2:
            value=dict(hint,pair=tuple(sorted(pair)))
            branch=[materials[k] for k in pair if materials[k]['kind']=='branch_outlet']
            if branch:value['dn']=min(p['dn'] for c in branch for p in c['ports'] if p['dn']>0)
            else:
                port_sizes=[{p['dn'] for p in materials[k]['ports'] if math.dist(p['point'],hint['point'])<=.02 and p['dn']>0} for k in pair]
                shared=set.intersection(*port_sizes)
                if len(shared)==1:value['dn']=shared.pop()
            hint_by_point[(hint['unit'],point_key(hint['point']),round(value['dn'],6))].append(value)
            hint_by_position[(hint['unit'],point_key(hint['point']))].append(value)

    def nonweld(unit,p,pair):
        entries=[materials[k] for k in pair if k in materials]
        if any(c['kind'] in ('gasket','bolt') for c in entries):return True
        endpoint_types=[]
        for c in entries:
            types=[port['end_type'] for port in c['ports'] if math.dist(port['point'],p)<=.02]
            endpoint_types+=types
            if c['manufactured_fixed'] and ('FL' in c['skey'].upper() or 'FLGD' in c['description'].upper()):return True
        if any(t.startswith('FL') for t in endpoint_types):return True
        if len(entries)==2 and all(c['kind']=='flange' for c in entries):return True
        return False

    # Match the precision already used by local source binding without moving
    # any geometry. A neighbouring bucket is searched only within 0.02 mm;
    # multiple candidates remain ambiguous rather than choosing the nearest.
    port_cells=defaultdict(list)
    def port_cell(p):return tuple(math.floor(float(v)/.02) for v in p)
    for key,c in materials.items():
        if c['kind'] in ('gasket','bolt','branch_marker','support'):continue
        for port in c['ports']:port_cells[(c['unit'],port_cell(port['point']))].append((key,port))
    def nearby_ports(unit,p):
        cell=port_cell(p)
        return [(k,port) for x in (-1,0,1) for y in (-1,0,1) for z in (-1,0,1)
            for k,port in port_cells.get((unit,(cell[0]+x,cell[1]+y,cell[2]+z)),[])
            if math.dist(port['point'],p)<=.02]

    rows=[];provenance=[];explicit_points=set();covered=set();covered_interfaces=set();unbound=[]
    def append_weld(w,pair):
        p=w['point'];dn=float(w['dn']);pair=list(dict.fromkeys(tuple(k) for k in pair))[:2]
        if not math.isfinite(dn) or dn<=0:raise ValueError(f'Weld bore unavailable: {w.get("refs")}')
        i=len(rows);row={c:None for c in COLUMNS}
        row.update(单元号=w['unit'],管线号=w['line'],焊点编号='',公称直径=dn,焊点外径=idf.get_outer_diameter_mm(dn),
            英制=float(idf.PIPE_NPS_BY_DN.get(dn,dn/25.4)),焊点类型='S',焊接类型=w.get('weld_type','bw'),焊点位置=coordinate(p),吋径=float(idf.PIPE_NPS_BY_DN.get(dn,dn/25.4)))
        for side,key in enumerate(pair,1):
            c=materials[key];c['welds'].append(i)
            row.update({f'材料唯一码{side}':key[1],f'焊接材料{side}':c['code'],f'描述{side}':c['description'],
                f'数量{side}':c['length_m'] if c['kind']=='pipe' else 1.,f'单位{side}':'米' if c['kind']=='pipe' else '个',
                f'元件{side}坐标':coordinate(np.mean(np.array(c['geometry']),axis=0)) if c['geometry'] else None})
        if len(pair)!=2:unbound.append(i)
        provenance.append(dict(index=i,**w,materials=pair,source_status='bound' if len(pair)==2 else 'unbound'))
        rows.append(row)
    for identity,w in sorted(raw_welds.items(),key=lambda kv:(kv[1]['unit'],kv[1]['line'],kv[1]['ref'])):
        p=w['ports'][0]['point'];dn=w['ports'][0]['dn'];point=(w['unit'],point_key(p),round(dn,6))
        points=[port['point'] for port in w['ports']]
        for pos in points:explicit_points.add((w['unit'],point_key(pos),round(dn,6)))
        choices=[h for pos in points for h in hint_by_point.get((w['unit'],point_key(pos),round(dn,6)),[])]
        master_keys={key for identity in original_ids.get((w['source_file'],w['master']),[]) for pos in points for key in at_point(identity,pos)}
        if not choices and any(materials[k]['kind']=='branch_outlet' for k in master_keys):
            choices=[h for pos in points for h in hint_by_position.get((w['unit'],point_key(pos)),[])]
        matching={tuple(h['pair']) for h in choices if not master_keys or set(h['pair']) & master_keys}
        pair=list(next(iter(matching))) if len(matching)==1 else []
        if not pair:
            branch=any(materials[k]['kind']=='branch_outlet' for k in master_keys)
            candidates={k for pos in points for k,port in nearby_ports(w['unit'],pos) if abs(port['dn']-dn)<.01 or k in master_keys or branch and materials[k]['kind']=='pipe'}
            candidates.update(master_keys)
            if len(candidates)==2:pair=sorted(candidates)
            elif len(master_keys)==2:pair=sorted(master_keys)
            elif len(master_keys)==1:pair=sorted(master_keys)
            elif len(candidates)==1:pair=sorted(candidates)
        weld_type=next((h['weld_type'] for h in choices if tuple(sorted(pair))==h['pair']),'bw')
        if pair:
            types=[port['end_type'] for k in pair for port in materials[k]['ports'] if math.dist(port['point'],p)<=.02]
            if 'SC' in types:weld_type='scw'
            elif 'SW' in types:weld_type='sw'
            covered.add((point,tuple(sorted(pair))))
            if len(pair)==2:
                for pos in points:covered_interfaces.add(((w['unit'],point_key(pos)),tuple(sorted(pair))))
        append_weld(dict(unit=w['unit'],line=w['line'],point=p,dn=dn,origin='source',refs=w['refs'],
            source_uid=w['uid'],original_id=w['original_id'],source_records=w['source_records'],connection_points=points,weld_type=weld_type),pair)
    derived={}
    for point,hints_here in hint_by_point.items():
        if point in explicit_points:continue
        for h in hints_here:
            pair=h['pair']
            if (point[:2],pair) in covered_interfaces:continue
            if nonweld(h['unit'],h['point'],pair):continue
            identity=(point,pair)
            if identity not in derived:derived[identity]=dict(unit=h['unit'],line=h['line'],point=h['point'],dn=h['dn'],pair=pair,
                origin='missing_weld_joint',refs=[h['source_file']],source_uid='',weld_type=h['weld_type'])
    for w in stock_joints:
        point=(w['unit'],point_key(w['point']),round(w['dn'],6))
        if point not in explicit_points:derived[(point,tuple(sorted(w['pair'])))]=w
    for _,w in sorted(derived.items(),key=lambda kv:str(kv[0])):append_weld({k:v for k,v in w.items() if k!='pair'},w['pair'])
    counters=Counter()
    for i,row in enumerate(rows):
        key=(row['单元号'],row['管线号']);counters[key]+=1
        prefix='W' if provenance[i]['origin']=='source' else 'P' if provenance[i]['origin']=='stock_split' else 'G'
        row['焊点编号']=prefix+f'{counters[key]:05d}';provenance[i]['output_weld_id']=row['焊点编号']

    # Source port adjacency, including zero-thickness gaskets, remains separate
    # from the welded material graph used for transport checks.
    physical_graph=defaultdict(set)
    for node,entries in node_parts.items():
        keys=[k for k in entries if materials[k]['kind'] not in ('bolt','branch_marker','support')]
        if len(keys)==2:
            a,b=keys;physical_graph[a].add(b);physical_graph[b].add(a)
        elif len(keys)==3:
            gasket=[k for k in keys if materials[k]['kind']=='gasket']
            if len(gasket)==1 and len({point_key(p['point']) for p in materials[gasket[0]]['ports']})==1:
                for k in keys:
                    if k!=gasket[0]:physical_graph[gasket[0]].add(k);physical_graph[k].add(gasket[0])
    assembly=[];seen=set()
    for key,c in materials.items():
        if c['kind']!='flange' or len(c['welds'])!=1:continue
        a=c['welds'][0]
        for adjacent in physical_graph[key]:
            if materials[adjacent]['kind'] not in ('gasket','valve','instrument','other','pipe'):continue
            path=[key];previous,current=key,adjacent
            while current not in path:
                path.append(current);part=materials[current]
                if part['kind']=='flange':
                    if len(part['welds'])!=1:break
                    b=part['welds'][0];token=tuple(sorted((a,b)))
                    if a!=b and token not in seen and (rows[a]['单元号'],rows[a]['管线号'])==(rows[b]['单元号'],rows[b]['管线号']):
                        delta=np.array(provenance[b]['point'])-provenance[a]['point'];length=np.linalg.norm(delta)
                        if length>0:
                            axis=delta/length;valid=True
                            for k in path:
                                own=materials[k];points=[p['point'] for p in own['ports'] if p['role']=='END-POINT']
                                if own['kind'] in ('valve','instrument') and not own['inline']:valid=False;break
                                if own['kind']=='pipe' and not own['manufactured_fixed']:valid=False;break
                                if len(points)!=2:valid=False;break
                                direction=np.array(points[1])-points[0];norm=np.linalg.norm(direction)
                                if norm>.01 and abs(float(np.dot(direction/norm,axis)))<np.cos(np.radians(3)):valid=False;break
                            if valid:
                                seen.add(token);assembly.append(dict(weld_a=a,weld_b=b,axis=list(map(float,axis)),materials=path,source='source_ports'))
                    break
                if part['welds'] or (part['kind']=='pipe' and not part['manufactured_fixed']):break
                if part['kind'] not in ('gasket','valve','instrument','other','pipe'):break
                choices=physical_graph[current]-{previous}
                if len(choices)!=1:break
                previous,current=current,next(iter(choices))
    valve_facts,valve_audit,valve_warnings=valve_flange_facts(materials,physical_graph,node_parts,provenance,point_key)
    warnings.extend(valve_warnings)
    equipment_facts,equipment_audit,equipment_warnings=equipment_first_welds(materials,interfaces,provenance)
    warnings.extend(equipment_warnings)
    equipment=[]
    for interface in interfaces:
        if interface['source_type']=='END-CONNECTION-EQUIPMENT':
            for p in interface['points']:equipment.append(dict(source_unit=interface['unit'],管线号=interface['line'],设备位号=interface['attributes'].get('DEVICE-ID') or interface['attributes'].get('CONNECTION-REFERENCE','unknown'),设备法兰口坐标=coordinate(p)))
    warnings.extend(dict(kind='source_weld_unbound',index=i,source_uid=provenance[i]['source_uid']) for i in unbound)
    return dict(schema='prefab-source-v1',rows=rows,components=list(materials.values()),weld_provenance=provenance,
        assembly_links=assembly,valve_flange_requirements=valve_facts,valve_direction_audit=valve_audit,
        interfaces=interfaces,equipment=equipment,parser_connection_facts=connection_facts,equipment_first_weld_requirements=equipment_facts,
        equipment_first_weld_audit=equipment_audit,warnings=warnings,manifest=manifest,
        summary=dict(files=len(manifest),source_records=sum(len(w['refs']) for w in raw_welds.values()),
            unique_source_welds=len(raw_welds),generated_welds=len(derived),output_welds=len(rows),unbound_welds=len(unbound),
            assembly_links=len(assembly),valves=len(valve_audit),directional_valves=sum(v['direction_status']=='confirmed' for v in valve_audit),
            primary_spindle_direction_valves=sum(v['direction_status']=='primary_direction' for v in valve_audit),
            unknown_spindle_direction_valves=sum(v['direction_status']=='unknown' for v in valve_audit),
            directional_valve_flange_welds=len({v['weld_index'] for v in valve_facts}),
            directional_valve_unconfirmed_ports=len(valve_warnings),
            equipment_interfaces=len(equipment_audit),equipment_first_welds=len({f['weld_index'] for f in equipment_facts}),
            equipment_unconfirmed_interfaces=len(equipment_warnings),
            stock_cs_m=stock_cs_m,stock_ss_m=stock_ss_m,source_labels='reference_only'))
