"""Source tee port facts; no S/F decisions and no diameter/order inference."""
from itertools import combinations
import math

PORT_TOLERANCE_MM = .02  # Same source-coordinate precision allowance as joint binding.


def tee_port_identity(ports, source_format, segments=()):
    points = [tuple(p['point']) for p in ports]
    if len(points) != 3 or len(set(points)) != 3:
        return dict(status='unconfirmed', reason='source_tee_requires_three_distinct_ports')
    if source_format == 'PCF':
        main = [tuple(p['point']) for p in ports if p['role'] == 'END-POINT']
        branch = [tuple(p['point']) for p in ports if p['role'] == 'BRANCH1-POINT']
        if len(main) != 2 or len(branch) != 1:
            return dict(status='unconfirmed', reason='pcf_tee_roles_incomplete_or_conflicting')
        return dict(status='confirmed', basis='pcf_explicit_port_roles',
                    main_points=sorted(main), branch_point=branch[0])
    if source_format != 'IDF' or len(segments) != 3 or sorted(s['identifier'] for s in segments) != [45,46,47]:
        return dict(status='unconfirmed', reason='idf_tee_segments_incomplete')
    common = set(map(tuple, (segments[0]['start'], segments[0]['end'])))
    for segment in segments[1:]:
        common &= set(map(tuple, (segment['start'], segment['end'])))
    if len(common) != 1:
        return dict(status='unconfirmed', reason='idf_tee_shared_center_not_unique')
    center = next(iter(common))
    outer = [tuple(s['end']) if tuple(s['start']) == center else tuple(s['start']) for s in segments]
    if center in outer or len(set(outer)) != 3 or set(outer) != set(points):
        return dict(status='unconfirmed', reason='idf_tee_segment_ports_conflict')
    vectors = [[p[i]-center[i] for i in range(3)] for p in points]
    lengths = [math.sqrt(sum(x*x for x in v)) for v in vectors]
    opposed = []
    for a,b in combinations(range(3),2):
        u,v = vectors[a],vectors[b]
        if min(lengths[a],lengths[b]) <= PORT_TOLERANCE_MM:
            continue
        cross = (u[1]*v[2]-u[2]*v[1], u[2]*v[0]-u[0]*v[2], u[0]*v[1]-u[1]*v[0])
        # Both endpoints must lie on the same center line, on opposite sides.
        offset = math.sqrt(sum(x*x for x in cross))/min(lengths[a],lengths[b])
        if sum(x*y for x,y in zip(u,v)) < 0 and offset <= PORT_TOLERANCE_MM:
            opposed.append((a,b))
    if len(opposed) != 1:
        return dict(status='unconfirmed', reason='idf_tee_main_axis_not_unique')
    a,b = opposed[0]
    branch = next(i for i in range(3) if i not in (a,b))
    return dict(status='confirmed', basis='idf_shared_center_opposed_legs', center=center,
                main_points=sorted((points[a],points[b])), branch_point=points[branch])


def tee_weld_ends(model, key, welds):
    """Map actual material-side source connection points to three unique welds."""
    fact = model.source_parts.get(key)
    identity = (fact or {}).get('tee_port_identity', {})
    if identity.get('status') != 'confirmed':
        return None, identity.get('reason', 'source_tee_port_identity_missing')
    main = identity['main_points']; branch = identity['branch_point']
    ports = [*main, branch]
    mapping = {}
    for i in welds:
        weld = model.source_context['weld_provenance'][i]
        # Identify this tee's material side independently of its neighbour.
        # S-F005 already protects a weld with an unknown opposite material;
        # that does not erase the known tee port or invalidate its other ports.
        if [list(k) for k in weld['materials']].count(list(key)) != 1:
            return None, 'source_tee_material_side_not_unique'
        connections = weld.get('connection_points') or [weld['point']]
        candidates = [n for n,p in enumerate(ports)
                      if any(math.dist(p,q) <= PORT_TOLERANCE_MM for q in connections)]
        if len(candidates) != 1 or candidates[0] in mapping:
            return None, 'source_tee_port_weld_mapping_not_unique'
        mapping[candidates[0]] = i
    if set(mapping) != {0,1,2}:
        return None, 'source_tee_port_weld_mapping_incomplete'
    # Retain historical weld ordering for equal-length/height selection ties.
    a,b = sorted((mapping[0],mapping[1]))
    return (a,b,mapping[2]), identity['basis']


def partial_tee_branch(model, key, welds):
    """A known branch does not require both main welds to exist in this scope.

    Non-billable continuation records can describe real connected equipment.
    Require a bound two-material joint for those references, never infer a
    missing weld or transfer a rule to a nearby material/geometry variant.
    """
    fact = model.source_parts.get(key, {})
    identity = fact.get('tee_port_identity', {})
    if identity.get('status') != 'confirmed':
        return None, identity.get('reason', 'source_tee_port_identity_missing')
    ports = [*identity['main_points'], identity['branch_point']]
    mapping = {}
    for i in welds:
        weld = model.source_context['weld_provenance'][i]
        materials = [tuple(k) for k in weld['materials']]
        if materials.count(key) != 1:
            return None, 'source_tee_material_side_not_unique'
        connections = weld.get('connection_points') or [weld['point']]
        candidates = [n for n,p in enumerate(ports)
                      if any(math.dist(p,q) <= PORT_TOLERANCE_MM for q in connections)]
        if len(candidates) != 1 or candidates[0] in mapping:
            return None, 'source_tee_port_weld_mapping_not_unique'
        mapping[candidates[0]] = i
    branch = mapping.get(2)
    if branch is None:
        return None, 'source_tee_branch_has_no_weld'
    if not fact.get('outputs_material', True):
        weld = model.source_context['weld_provenance'][branch]
        materials = [tuple(k) for k in weld['materials']]
        if (weld.get('source_status') != 'bound' or len(set(materials)) != 2
                or any(k not in model.source_parts for k in materials)):
            return None, 'source_tee_reference_joint_ownership_unconfirmed'
    return branch, identity['basis']
