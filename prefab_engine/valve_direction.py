"""Explicit angled spindle facts and flange interfaces, independent of S-F016.

No FLOW numeric convention, endpoint ordering, nearest-neighbour search or model
geometry is used to infer an installation requirement.
"""
import re


PRIMARY = {'UP': 'Z', 'U': 'Z', 'DOWN': 'Z', 'D': 'Z',
           'NORTH': 'Y', 'N': 'Y', 'SOUTH': 'Y', 'S': 'Y',
           'EAST': 'X', 'E': 'X', 'WEST': 'X', 'W': 'X'}
UNKNOWN = {'', '-', 'NONE', 'NULL', 'UNKNOWN', 'UNSET', 'N/A', 'NA'}
NUMBER = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)'
COMPASS = r'(?:NORTH|SOUTH|EAST|WEST|UP|DOWN|[NSEWUD])'
DEGREE = r'(?:DEG\.?|DEGREES?|°|度)'
COMPOUND = re.compile(rf'({COMPASS})\s*({NUMBER})\s*(?:{DEGREE}\s*)?({COMPASS})')
SPATIAL = re.compile(rf'HOR\s+({NUMBER})\s*{DEGREE}\s+VOR\s+({NUMBER})\s*{DEGREE}')


def spindle_value(value):
    """Classify only a complete, known spindle expression; never search prose.

    DIRECTION is a text annotation. Its first $-separated item describes the
    spindle in the current exports; subsequent HANDLE instructions are ignored.
    An unsupported annotation remains unknown rather than triggering S-F037.
    """
    text = '' if value is None else str(value).strip()
    spindle = text.split('$', 1)[0].strip()
    normalized = re.sub(r'\s+', ' ', spindle.upper())
    if normalized in UNKNOWN:
        return dict(value=spindle, status='unknown', syntax='missing')
    if normalized in PRIMARY:
        return dict(value=spindle, status='primary_direction', syntax='primary')
    match = COMPOUND.fullmatch(normalized)
    if match and PRIMARY[match[1]] != PRIMARY[match[3]]:
        return dict(value=spindle, status='confirmed', syntax='compass_angle')
    if SPATIAL.fullmatch(normalized):
        return dict(value=spindle, status='confirmed', syntax='horizontal_vertical_angles')
    return dict(value=spindle, status='unknown', syntax='unsupported')


def valve_direction(component):
    """S-F037 requires a positively identified spindle angle, not a valve type."""
    if component['kind'] != 'valve':
        return dict(status='unknown', evidence=[], observations=[])
    evidence, observations = [], []
    attributes = {str(k).upper(): v for k, v in component.get('attributes', {}).items()}
    for name in ('SPINDLE-DIRECTION', 'DIRECTION'):
        value = attributes.get(name)
        observation = dict(field=name, raw=value, **spindle_value(value))
        observations.append(observation)
        if observation['status'] == 'confirmed':
            evidence.append(dict(kind='angled_spindle_orientation', field=name,
                                 value=observation['value'], syntax=observation['syntax']))
    if evidence:
        status = 'confirmed'
    elif any(o['syntax'] == 'unsupported' for o in observations):
        status = 'unknown'
    elif any(o['status'] == 'primary_direction' for o in observations):
        status = 'primary_direction'
    else:
        status = 'unknown'
    return dict(status=status, evidence=evidence, observations=observations)


def valve_flange_facts(materials, physical_graph, node_parts, provenance, point_key):
    """Follow each valve port through gaskets to its actual adjacent flange.

    This intentionally does not require the two valve arms to be collinear.
    Welded valves retain S-F007. Unknown chains are audited, never distance-paired.
    """
    requirements, audit, warnings = [], [], []
    for key, valve in sorted(materials.items()):
        if valve['kind'] != 'valve':
            continue
        direction = valve_direction(valve)
        evidence = direction['evidence']
        record = dict(unit=valve['unit'], valve=list(key), skey=valve['skey'],
                      description=valve['description'], source_file=valve['source_file'],
                      source_line=valve['source_line'], direction_status=direction['status'],
                      direction_basis=evidence, spindle_observations=direction['observations'], ports=[])
        for port_index, port in enumerate(valve['ports']):
            status = dict(port_index=port_index, point=port['point'], status='unconfirmed')
            record['ports'].append(status)
            # A direct valve weld is already a hard F under S-F007.
            if any(point_key(port['point']) in {point_key(p) for p in provenance[i].get('connection_points', [provenance[i]['point']])}
                   for i in valve['welds']):
                status['status'] = 'direct_valve_weld'
                continue
            if port['end_type'] in ('BW', 'SW', 'SC', 'SCW', 'TH', 'CP', 'PL'):
                status['status'] = 'not_flanged'
                continue
            choices = physical_graph.get(key, set()) & set(node_parts.get((valve['unit'], point_key(port['point'])), ()))
            previous, path = key, [key]
            while len(choices) == 1:
                current = next(iter(choices))
                if current in path:
                    status['status'] = 'cyclic_connection'
                    break
                path.append(current)
                part = materials[current]
                if part['kind'] == 'flange':
                    status.update(flange=list(current), path=[list(k) for k in path])
                    blind = part['source_type'] == 'FLANGE-BLIND' or part['skey'].upper() == 'FLBL' or bool(
                        re.search(r'盲板|盲法兰|\bBLIND\s+FLANGE\b', part['description'], re.I))
                    if not part['welds'] and blind:
                        status['status'] = 'blind_flange_no_weld'
                    elif len(part['welds']) == 1 and provenance[part['welds'][0]]['source_status'] == 'bound':
                        index = part['welds'][0]
                        status.update(status='flange_weld', weld_index=index)
                        if evidence:
                            requirements.append(dict(unit=valve['unit'], valve=list(key), flange=list(current),
                                weld_index=index, port_index=port_index, direction_basis=evidence,
                                materials=[list(k) for k in path], source='source_ports'))
                    else:
                        status['status'] = 'flange_weld_not_unique'
                    break
                if part['kind'] != 'gasket' or part['welds']:
                    status.update(status='intermediate_not_gasket', material=list(current))
                    break
                choices = physical_graph.get(current, set()) - {previous}
                previous = current
            else:
                status['status'] = 'connection_missing' if not choices else 'connection_ambiguous'
            if evidence and status['status'] not in ('flange_weld', 'direct_valve_weld', 'not_flanged', 'blind_flange_no_weld'):
                warnings.append(dict(kind='directional_valve_flange_unconfirmed', unit=valve['unit'],
                    valve=list(key), port_index=port_index, status=status['status'], source_file=valve['source_file']))
        audit.append(record)
    return requirements, audit, warnings
