"""S-F014 source dimensions and explicit fallback estimates, in millimetres.

This changes only the accumulated-length metric. Physical pipe lengths,
transport geometry, welds and source coordinates are never changed.
"""
from dataclasses import replace
from itertools import combinations
import math
import numpy as np

PRECISION_MM=.02
LINEAR_KINDS={'flange','concentric_reducer','reducer','valve','instrument','coupling'}
DIMENSION_COLUMNS=('unit','material','kind','source_file','source_line','basis','status','reason',
                   'legacy_folded_length_m','base_length_mm','margin_ratio','margin_mm','accumulated_length_m')


def distinct(points):
    result=[]
    for p in points:
        p=tuple(float(x) for x in p)
        if len(p)!=3 or not all(math.isfinite(x) for x in p):continue
        if not any(math.dist(p,q)<=1e-8 for q in result):result.append(p)
    return result


def on_axis(points,a,b):
    a=np.array(a);v=np.array(b)-a;length=float(np.linalg.norm(v))
    if length<=PRECISION_MM:return False
    axis=v/length
    return all(float(np.linalg.norm((np.array(p)-a)-np.dot(np.array(p)-a,axis)*axis))<=PRECISION_MM for p in points)


def source_centers(fact,ports):
    evidence=fact.get('dimension_evidence',{})
    if evidence.get('format')=='PCF':
        return distinct(p['point'] for p in evidence['points'] if p['role']=='CENTRE-POINT')
    segments=evidence.get('segments',[])
    if segments:
        common=set(map(tuple,(segments[0]['start'],segments[0]['end'])))
        for s in segments[1:]:common &= {tuple(s['start']),tuple(s['end'])}
        return [p for p in common if all(math.dist(p,q)>PRECISION_MM for q in ports)]
    return []


def pipe_axis_from_weld(model,index,blocked):
    """An axis needs actual pipe evidence; no reducer chord as a substitute."""
    visited=set()
    while (index,blocked) not in visited:
        visited.add((index,blocked));other=model.other_part(index,blocked)
        if other is None:return None
        fact=model.source_parts.get(other.key,{})
        pts=distinct(p['point'] for p in fact.get('ports',[]) if p['role']=='END-POINT')
        if len(pts)!=2 or not on_axis(fact.get('geometry',pts),*pts):return None
        v=np.array(pts[1])-pts[0];axis=v/np.linalg.norm(v)
        if other.kind=='pipe':return axis
        if other.kind not in LINEAR_KINDS or len(other.welds)!=2:return None
        index=next(i for i in other.welds if i!=index);blocked=other.key
    return None


def dimension(model,key):
    part=model.parts[key];fact=model.source_parts[key]
    ports=distinct(p['point'] for p in fact.get('ports',[]))
    if part.kind=='pipe':
        length=fact.get('length_m')
        if length is not None and math.isfinite(length) and length>0:
            return length*1000,'source_pipe_length',''
        return None,None,'pipe_source_length_missing'
    if part.kind in LINEAR_KINDS and len(ports)==2:
        if (not any(t in fact.get('source_type','') for t in ('ANGLE','RETURN','OFFSET'))
                and on_axis(fact.get('geometry',ports),*ports)):
            return math.dist(*ports),'source_straight_port_distance',''
        return None,None,'source_component_not_confirmed_straight'
    if part.kind=='eccentric_reducer' and len(ports)==2 and len(part.welds)==2:
        axes=[pipe_axis_from_weld(model,i,key) for i in part.welds]
        if all(a is not None for a in axes) and abs(float(np.dot(*axes)))>=1-1e-8:
            length=abs(float(np.dot(np.array(ports[1])-ports[0],axes[0])))
            if length>PRECISION_MM:return length,'source_eccentric_axial_length',''
        return None,None,'eccentric_reducer_pipe_axes_unconfirmed'
    if part.kind=='tee' and len(ports)==3:
        identity=fact.get('tee_port_identity',{})
        centers=source_centers(fact,ports)
        if identity.get('status')=='confirmed' and len(centers)==1:
            center=centers[0]
            a,b=identity['main_points']
            if on_axis([center],a,b) and math.dist(a,center)+math.dist(center,b)<=math.dist(a,b)+PRECISION_MM:
                return sum(math.dist(p,center) for p in ports),'source_tee_center_to_port_sum',''
        return None,None,'tee_center_and_port_dimensions_unconfirmed'
    if part.kind=='elbow' and len(ports)==2 and len(part.welds)==2:
        centers=source_centers(fact,ports)
        if len(centers)!=1:return None,None,'elbow_tangent_center_unconfirmed'
        center=np.array(centers[0]);a,b=(np.array(p)-center for p in ports)
        la,lb=float(np.linalg.norm(a)),float(np.linalg.norm(b))
        if min(la,lb)<=PRECISION_MM or abs(la-lb)>max(PRECISION_MM,max(la,lb)*1e-5):
            return None,None,'elbow_equal_tangent_legs_unconfirmed'
        # Match each actual weld to one source endpoint, then prove its
        # neighboring pipe axis follows that tangent. A center point alone
        # does not prove it is a tangent intersection rather than arc center.
        for i in part.welds:
            w=model.source_context['weld_provenance'][i]
            matches=[n for n,p in enumerate(ports) if any(math.dist(p,q)<=PRECISION_MM
                for q in w.get('connection_points') or [w['point']])]
            axis=pipe_axis_from_weld(model,i,key)
            if len(matches)!=1 or axis is None:return None,None,'elbow_adjacent_pipe_tangent_unconfirmed'
            leg=(a,b)[matches[0]];cross=float(np.linalg.norm(np.cross(leg,axis)))
            if cross>PRECISION_MM:return None,None,'elbow_adjacent_pipe_tangent_conflict'
        theta=math.pi-math.acos(float(np.clip(np.dot(a,b)/(la*lb),-1,1)))
        if not 1e-6<theta<math.pi-1e-6:return None,None,'elbow_turn_angle_invalid'
        radius=(la+lb)/2/math.tan(theta/2)
        return radius*theta,'source_elbow_arc_from_proven_tangents',''
    return None,None,'source_dimension_not_confirmed_for_kind'


def apply_source_dimensions(model,policy):
    records=[]
    for key,part in list(model.parts.items()):
        fact=model.source_parts.get(key)
        if fact is None:continue
        base,basis,reason=dimension(model,key)
        status='source_geometry'
        legacy=part.folded_length
        if base is None:
            status='estimated_fallback';basis='fallback_5D_or_known_port_span'
            spans=[math.dist(a,b) for a,b in combinations(distinct(p['point'] for p in fact.get('ports',[])),2)]
            # A port span is a lower bound, not an invented actual length.
            # Keep the existing estimate and do not shrink below that bound.
            base=max(([legacy*1000] if legacy is not None else [])+spans,default=None)
        effective=None if base is None else base*(1+policy.source_length_margin_ratio)/1000
        model.parts[key]=replace(part,folded_length=effective)
        record=dict(unit=key[0],material=key[1],kind=part.kind,source_file=fact.get('source_file'),
            source_line=fact.get('source_line'),basis=basis,status=status,reason=reason,
            legacy_folded_length_m=legacy,base_length_mm=base,margin_ratio=policy.source_length_margin_ratio,
            margin_mm=None if base is None else base*policy.source_length_margin_ratio,
            accumulated_length_m=effective)
        records.append(record)
        if status=='estimated_fallback':
            model.quality.append(dict(kind='source_length_estimate_fallback',material=key,reason=reason,basis=basis))
    return records
