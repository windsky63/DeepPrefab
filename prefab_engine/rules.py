"""Compile construction facts into requirements and candidate hints.

Builders never mutate S/F. Provisional semantic changes are documented in the rule list.
"""
from collections import defaultdict
from dataclasses import replace
from itertools import combinations
import re

import numpy as np
import pandas as pd

from .domain import Requirement, DisjointSet
from .topology import clean, number, point
from .materials import description_matches, MATERIAL_DESCRIPTION_PATTERNS
from .tee_ports import tee_weld_ends, partial_tee_branch
from .equipment_paths import equipment_interface_paths


REGISTRY = {
    'S-F000': ('initialization', 'default prefab'),
    'S-F002': ('initialization', 'fitting-to-fitting provenance'),
    'S-F005': ('fixed', 'missing connection/material facts'),
    'S-F006': ('fixed', 'slope straight-pipe end requirements'),
    'S-F007': ('fixed', 'valve/instrument connections'),
    'S-F037': ('fixed', 'explicit angled-spindle valve adjacent flange welds'),
    'S-F008': ('fixed', 'reinforcing connections'),
    'S-F009': ('fixed', 'thread/PVC connections'),
    'S-F010': ('fixed', 'equipment interface coordinates'),
    'S-F011': ('fixed', 'eccentric-reducer small end'),
    'S-F003': ('local', 'tee branch and whole-pipe main ends'),
    'S-F004': ('fixed', 'two straight pipes total >11m'),
    'S-F012': ('fixed', 'actual opposite straight-pipe length +2D >=12m'),
    'S-F015': ('local', 'pipe between two elbows'),
    'S-F017': ('local', 'two long straight arms; sequential shorter-side selection'),
    'S-F022': ('local/review', 'branch-outlet parent eligibility'),
    'S-F024': ('coupling', 'one-to-one jacket equivalence'),
    'S-F025': ('local', 'horizontal oblique two-elbow bundle'),
    'S-F030': ('fixed', 'vertical tee installation geometry'),
    'S-F033': ('fixed', 'cross-line straight-pipe external ends'),
    'S-F031': ('adjustment', 'actual same-equipment interface paths'),
    'S-F013': ('component', 'complete arbitrary-plane geometry'),
    'S-F018': ('component', 'fixed-axis transport envelope'),
    'S-F014': ('component', 'deduplicated folded length'),
    'S-F016': ('adjustment', 'ordinary physically connected same-direction runs'),
    'S-F010-2': ('candidate', 'flange candidate hint, no numeric-order hard cuts'),
    'S-F019': ('candidate', 'cap prefab candidate'),
    'S-F020': ('candidate', 'physical terminal/flange candidate'),
    'S-F021': ('candidate', 'elbow restoration candidate'),
    'S-F021-1': ('candidate', 'equipment-side restoration candidate'),
}
DISABLED = ['S-F001', 'S-F004-1', 'S-F010-1', 'S-F023', 'S-F029', 'S-F034', 'S-F035', 'S-F036']


class CompiledRules:
    def __init__(self, topology, policy, equipment):
        self.model, self.policy = topology, policy
        self.hard = defaultdict(list)
        self.requirements = []
        self.hints = defaultdict(set)
        self.adjustment_exempt = set()  # Immutable construction exception, independent of display labels.
        self.warnings = list(topology.quality)
        self.warnings.extend((topology.source_context or {}).get('warnings',[]))
        self.alias = DisjointSet(topology.n)
        self.equipment = equipment
        self.device_points = set()
        self.device_ports = defaultdict(list)
        self.interface_path_audit = []
        self.adjustment_substitution_audit = []
        self.adjustment_substitution_rejections = []
        self._equipment()
        self._jacket_pairs()
        self._fixed_rows()
        self._equipment_first_welds()
        self._directional_valve_flanges()
        self._parts()
        if self.policy.adjustment_mode == 'ordinary_actual_straight_runs':
            self._ordinary_adjustment_runs()
            if self.policy.local_elbow_adjustment_substitution:
                self._local_elbow_adjustment_substitutions()
        self._interface_paths()
        # An outer hard field requirement is also respected by its paired inner weld.
        for group in self.alias.groups():
            causes = [cause for i in group for cause in self.hard[i]]
            if causes:
                for i in group:
                    for cause in causes:
                        if cause not in self.hard[i]:
                            self.hard[i].append(cause)
        self.hard = {i: causes for i, causes in self.hard.items() if causes}
        for i, causes in self.hard.items():
            data = [cause for cause in causes if cause.get('basis') == 'data_protection']
            if data:
                self.warnings.append(dict(kind='data_protection', index=i, causes=data))
        self.aliases = {i: group for group in self.alias.groups() for i in group}
        self.requirements.sort(key=lambda r: (r.phase, r.rule, r.key))

    def fixed(self, idx, rule, reason):
        basis = 'data_protection' if any(word in reason for word in ('无法', '缺失', '不足', '无效', '不唯一', '没有唯一')) else 'construction_policy'
        cause = dict(rule=rule, reason=reason, basis=basis)
        if cause not in self.hard[idx]:
            self.hard[idx].append(cause)

    def add(self, rule, token, choices, reason, watch=None, phase='local', **kwargs):
        choices = tuple(tuple(sorted(set(choice))) for choice in choices)
        watched = set(watch or ()) | {i for choice in choices for i in choice}
        self.requirements.append(Requirement(f'{rule}:{token}', rule, phase,
            tuple(sorted(watched)), choices, reason, **kwargs))

    def _row_pipe_quantity(self, index, fitting_key, require_metres=False):
        """Read the opposite pipe from this weld row, as sequential selection does."""
        model, row = self.model, self.model.rows[index]
        fitting_sides = [s for s in (1,2) if clean(row[f'材料唯一码{s}']) == fitting_key[1]]
        if len(fitting_sides) != 1:
            return None
        side = 3-fitting_sides[0]
        if model.kind(index,side) != 'pipe' or require_metres and clean(row[f'单位{side}']) != '米':
            return None
        quantity = number(row[f'数量{side}'])
        return quantity if quantity is not None and quantity > 0 else None

    def _directional_valve_flanges(self):
        for fact in (self.model.source_context or {}).get('valve_flange_requirements', []):
            evidence = [e for e in fact.get('direction_basis', []) if e.get('kind') == 'angled_spindle_orientation']
            if not evidence:
                continue  # Old type/primary-direction facts cannot trigger the narrowed rule.
            basis = '; '.join(f"{e['field']}={e['value']}" for e in evidence)
            self.fixed(fact['weld_index'], 'S-F037',
                f"阀杆明确带角度方向的阀门{fact['valve'][1]}相邻法兰{fact['flange'][1]}的焊接连接口必须现场（{basis}）")

    def _equipment_first_welds(self):
        for fact in (self.model.source_context or {}).get('equipment_first_weld_requirements', []):
            i=fact['weld_index']
            if (fact.get('source')!='source_ports_first_weld' or not 0<=i<self.model.n
                    or self.model.scope[i]!=(fact['unit'],fact['line'])
                    or self.model.points[i] is None
                    or np.linalg.norm(np.array(self.model.points[i])-fact['weld_point'])>.02):
                raise ValueError('设备首道焊口事实与当前焊口身份不一致')
            self.fixed(i,'S-F010',f"设备接口{fact['connection_reference']}沿源端口连接追踪的首道实际焊口现场要求")

    def _equipment(self):
        installations, connections = self.equipment
        if '设备法兰口坐标' in installations:
            for value in installations['设备法兰口坐标']:
                p = point(value)
                if p is not None:
                    self.device_points.add(tuple(round(x) for x in p))
        for _, row in connections.iterrows():
            if not {'管线号', '设备位号', '设备法兰口坐标'}.issubset(row.index):
                continue
            p = point(row['设备法兰口坐标'])
            if p is not None:
                rounded = tuple(round(x) for x in p)
                self.device_ports[clean(row['管线号'])].append((clean(row['设备位号']), rounded))
                self.device_points.add(rounded)
        if installations.empty and connections.empty:
            self.warnings.append(dict(kind='equipment_not_available', reason='设备接口相关要求未被真实数据覆盖'))

    def _jacket_pairs(self):
        model = self.model
        scopes = model.by_scope
        for (unit, line), outer in sorted(scopes.items()):
            if '(OUT)' not in line:
                continue
            inner = scopes.get((unit, line.replace('(OUT)', '').strip()))
            if not inner:
                self.warnings.append(dict(kind='jacket_inner_missing', line=line))
                continue
            candidates = []
            for a in inner:
                for b in outer:
                    if model.points[a] is None or model.points[b] is None:
                        continue
                    distance = float(np.linalg.norm(np.array(model.points[a]) - model.points[b]))
                    if distance <= self.policy.jacket_match_mm:
                        candidates.append((distance, a, b))
            used_inner, used_outer = set(), set()
            for _, a, b in sorted(candidates):
                if a not in used_inner and b not in used_outer:
                    self.alias.union(a, b)
                    used_inner.add(a)
                    used_outer.add(b)
            for b in outer:
                if b not in used_outer:
                    self.fixed(b, 'S-F024', '夹套外管没有唯一、有效的内管焊口匹配')
            for a in set(inner) - used_inner:
                self.warnings.append(dict(kind='jacket_inner_unmatched', index=a, line=line))

    def _fixed_rows(self):
        model = self.model
        for i, row in enumerate(model.rows):
            dn = number(row['公称直径'])
            kinds = (model.kind(i, 1), model.kind(i, 2))
            weld_type = clean(row['焊接类型']).lower()
            if dn is None or dn <= 0:
                self.fixed(i, 'S-F005', '公称直径无法核实')
                continue
            if any(not clean(row[c]) or clean(row[c]) == '-' for c in ['焊接材料1', '焊接材料2', '材料唯一码1', '材料唯一码2']):
                self.fixed(i, 'S-F005', '连接材料或唯一码缺失，保留现场并报告数据不足')
            if model.points[i] is None:
                self.fixed(i, 'S-F013', '本焊口坐标无效，不能证明预制组件几何合格')
            if model.source_context is not None and model.source_context['weld_provenance'][i]['source_status']!='bound':
                self.fixed(i, 'S-F005', '源焊口相邻材料未能唯一绑定，保留原记录并报告数据不足')
            if any(model.source_parts.get(k,{}).get('type_evidence',{}).get('classification_status')=='unconfirmed'
                   for k in model.parts_by_weld[i]):
                self.fixed(i, 'S-F005', '材料描述、SKEY及源记录均无法确认元件类型，保留现场并报告待核对')
            if any(k in ('cross',) for k in kinds):
                self.fixed(i, 'S-F005', '四通源类型已识别，但现有三通安装规则不能代替四通检查')
            if any(k in ('valve', 'instrument') for k in kinds):
                self.fixed(i, 'S-F007', '阀门/仪表连接现场要求')
            if weld_type in ('br', 'pad'):
                self.fixed(i, 'S-F008', '补强连接现场要求')
            if weld_type in ('scw', 'seton') or any(description_matches(row[f'描述{s}'], MATERIAL_DESCRIPTION_PATTERNS['npt_or_pvc']) for s in (1, 2)):
                self.fixed(i, 'S-F009', '螺纹形式或NPT/PVC描述现场要求')
            if model.source_context is None and model.points[i] is not None and tuple(round(x) for x in model.points[i]) in self.device_points:
                self.fixed(i, 'S-F010', '设备接口坐标保护')
            if kinds == ('pipe', 'pipe'):
                quantities = [model.side_part(i,s).length if model.side_part(i,s) is not None else None for s in (1,2)]
                # Transport protection applies to both small and large pipe joints.
                # Small diameter alone no longer makes a pipe-to-pipe joint fixed F.
                if None in quantities:
                    self.fixed(i, 'S-F004', '两直管长度无法核实')
                elif sum(quantities) > self.policy.straight_pair_limit_m:
                    self.fixed(i, 'S-F004', '两根直管合计超过11米，连接口必须现场')
                if weld_type == 'bw':
                    parts = [model.side_part(i, s) for s in (1, 2)]
                    if all(part is not None and len(part.welds) == 2 for part in parts):
                        ends = [next(j for j in part.welds if j != i) for part in parts]
                        if model.scope[ends[0]][1] != model.scope[ends[1]][1]:
                            for j in ends:
                                self.fixed(j, 'S-F033', '跨管线管子连接的外侧端口现场要求')
            if 'cap' in kinds:
                self.hints[i].add('S-F019')
            if 'flange' in kinds:
                self.hints[i].add('S-F010-2')
                other = next((model.side_part(i, s) for s in (1, 2) if kinds[s-1] == 'pipe'), None)
                if other is not None and len(other.welds) == 1:
                    self.hints[i].add('S-F020')
            if 'elbow' in kinds:
                self.hints[i].add('S-F021')

    def _parts(self):
        model = self.model
        for key, part in sorted(model.parts.items()):
            ends = part.welds
            if part.kind == 'pipe':
                slope_ends = self._slope_pipe_ends(part)
                points = [model.points[i] for i in slope_ends]
                if (len(points) == 2 and all(p is not None for p in points)
                        and np.all(np.abs(np.array(points[0])-points[1]) > self.policy.slope_coordinate_tolerance_mm + 1e-8)):
                    for i in slope_ends:
                        self.fixed(i, 'S-F006', f'直管两端x/y/z差值均超过{self.policy.slope_coordinate_tolerance_mm:g}毫米容差，现场找坡要求')
            if part.kind == 'pipe' and len(ends) == 2:
                elbows = [model.other_part(i, key) for i in ends]
                if all(p is not None and p.kind == 'elbow' and len(p.welds) == 2 for p in elbows):
                    external = tuple(next(j for j in elbow.welds if j != i) for i, elbow in zip(ends, elbows))
                    self.add('S-F015', key, tuple((i,) for i in ends), '两端弯头预制链需保留连接切口',
                        watch=ends + external, kind='pipe_elbows', ends=ends, external=external)
                    self._oblique_pipe(key, part, elbows)
            if part.kind == 'elbow' and len(ends) == 2:
                lengths = []
                for i in ends:
                    other = model.other_part(i, key)
                    length = other.length if other is not None and other.kind == 'pipe' else None
                    lengths.append(length)
                    diameter = number(model.rows[i]['公称直径'])
                    if length is not None and diameter is not None and length + .002 * diameter >= 12:
                        self.fixed(i, 'S-F012', '弯头对侧实际直管长度加2D达到12米')
                row_lengths = [self._row_pipe_quantity(i,key,require_metres=True) for i in ends]
                if all(length is not None and length + .002 * float(model.rows[i]['公称直径']) >= 2.5 for i, length in zip(ends, row_lengths)):
                    preferred = sorted(ends, key=lambda i: (row_lengths[ends.index(i)], -i))
                    self.add('S-F017', key, ((preferred[0],),), '两端均S时按顺序版选短管侧；等长选第二道',
                        watch=ends, kind='selected_cut', ends=ends)
            if part.kind == 'eccentric_reducer' and len(ends) == 2:
                diameters = [number(model.rows[i]['公称直径']) for i in ends]
                if None not in diameters and diameters[0] != diameters[1]:
                    self.fixed(ends[int(diameters[1] < diameters[0])], 'S-F011', '偏心异径管小头现场要求')
            if part.kind == 'tee' and len(ends) == 3:
                self._tee(key, part)
            elif part.kind == 'tee' and self.model.source_context is not None:
                branch, basis = partial_tee_branch(model, key, ends)
                if branch is not None:
                    self._tee_branch(key, branch)
                else:
                    self.warnings.append(dict(kind='partial_tee_branch_unconfirmed', material=key,
                        welds=ends, reason=basis))
            if part.kind == 'branch_outlet':
                self._outlet(key, part)

    def _slope_pipe_ends(self, part):
        """Keep weld coordinates as the slope evidence; remove proven host taps.

        A branch pipe's normal BW/SW connection to an outlet is a real end,
        not an extra host tap. Do not infer ends from diameter, row order,
        farthest points, or source material endpoint coordinates.
        """
        if len(part.welds) <= 2:
            return part.welds
        ends, taps = [], []
        for i in part.welds:
            other = self.model.other_part(i, part.key)
            weld_type = clean(self.model.rows[i]['焊接类型']).lower()
            if other is not None and other.kind == 'branch_outlet' and weld_type in ('boss','olet','ol','seton'):
                taps.append(i)
            else:
                ends.append(i)
        if len(ends) == 2:
            return tuple(ends)
        self.warnings.append(dict(kind='slope_pipe_main_ends_unconfirmed', material=part.key,
            welds=part.welds, excluded_host_taps=taps, remaining_welds=ends,
            reason='排除已确认支管台主管连接口后，仍不能唯一确定两端焊口；不按口径或最远距离猜测'))
        return ()

    def _tee(self, key, part):
        model, ends = self.model, part.welds
        if any(model.points[i] is None for i in ends):
            for i in ends:
                self.fixed(i, 'S-F003', '三通端口坐标不足，无法确认主管支管')
            return
        identified, basis = self._tee_ends(key, ends)
        if identified is None:
            for i in ends:
                self.fixed(i, 'S-F003', '三通主管支管身份或焊口对应不唯一，保守保留现场')
            self.warnings.append(dict(kind='tee_main_ambiguous', material=key, reason=basis))
            return
        a, b, branch = identified
        self._tee_branch(key, branch)
        self._tee_main(key, a, b, branch)

    def _tee_branch(self, key, branch):
        model = self.model
        other = model.other_part(branch, key)
        exception = False
        if other is not None and other.kind == 'pipe' and other.length is not None and other.length <= .3 and len(other.welds) == 2:
            opposite = next(i for i in other.welds if i != branch)
            fitting = model.other_part(opposite, other.key)
            exception = fitting is not None and fitting.kind == 'flange'
            if exception:
                self.hints[branch].add('S-F003')
                self.hints[opposite].add('S-F003')
                self.adjustment_exempt.update((branch,opposite))
        if not exception:
            self.fixed(branch, 'S-F003', '三通支管现场要求，未满足短管接法兰例外')

    def _tee_main(self, key, a, b, branch):
        model = self.model
        lengths = [self._row_pipe_quantity(i,key) for i in (a,b)]
        if all(length in (6.,12.) for length in lengths):
            if lengths[0] != lengths[1]:
                selected = a if lengths[0] > lengths[1] else b
            else:
                selected = a if model.points[a][2] <= model.points[b][2] else b
            self.add('S-F003', key, ((selected,),), '两道整管主管口均S时按顺序版选较长侧；等长选低标高，等高选第一道',
                watch=(a,b), kind='selected_cut', ends=(a,b))
        pa, pb, pc = (np.array(model.points[i]) for i in (a,b,branch))
        if abs(pa[0]-pb[0]) <= 50 and abs(pa[1]-pb[1]) <= 50 and abs(pa[2]-pb[2]) > 50:
            x,y = (pa[:2]+pb[:2])/2
            if min(pa[2],pb[2])-50 <= pc[2] <= max(pa[2],pb[2])+50 and abs(pc[0]-x)>50 and abs(pc[1]-y)>50:
                for i in (a,b):
                    self.fixed(i, 'S-F030', '竖直三通斜向支管几何要求主管两端现场')

    def _tee_ends(self, key, ends):
        if self.model.source_context is not None:
            return tee_weld_ends(self.model, key, ends)
        # Frozen legacy tables have no source identities; retain their original rule.
        pairs = sorted((float(np.linalg.norm(np.array(self.model.points[a])-self.model.points[b])),a,b)
                       for a,b in combinations(ends,2))
        if abs(pairs[-1][0]-pairs[-2][0]) < 1e-6:
            return None, 'legacy_tee_maximum_distance_not_unique'
        _,a,b = pairs[-1]
        return (a,b,next(i for i in ends if i not in (a,b))), 'legacy_weld_distance'

    def _outlet(self, key, part):
        model = self.model
        for i in part.welds:
            row = model.rows[i]
            parent = model.other_part(i, key)
            main = ()
            if parent is not None and parent.kind == 'pipe':
                largest = max(float(model.rows[j]['公称直径']) for j in parent.welds)
                main = tuple(j for j in parent.welds if float(model.rows[j]['公称直径']) == largest)
            if clean(row['焊接类型']).lower() in ('boss','olet','ol') and len(main) == 2 and i not in main:
                self.add('S-F022', (key,i), ((i,),), '主管两端均现场时，支管台主管连接口保留现场',
                    watch=(i,)+main, kind='outlet', ends=(i,), external=main)
                self.hints[i].add('S-F022-R')
            else:
                self.fixed(i, 'S-F022', '支管台支侧或无法唯一识别主管的连接口保留现场')

    def _oblique_pipe(self, key, part, elbows):
        model = self.model
        p,q = (model.points[i] for i in part.welds)
        if p is None or q is None:
            return
        dx,dy,dz = np.abs(np.array(p)-q)
        if dz > 50 or dx <= 50 or dy <= 50 or abs(dx-dy) <= 50:
            return
        choices = []
        for elbow in elbows:
            if all((model.other_part(i, elbow.key) is not None and model.other_part(i, elbow.key).kind == 'pipe') for i in elbow.welds):
                choices.append(elbow.welds)
        if choices:
            if len(choices) == 2:
                points = [model.points[choice[0]] for choice in choices]
                if any(p is None for p in points):
                    self.warnings.append(dict(kind='oblique_elbow_elevation_missing', material=key))
                    return
                selected = choices[0] if points[0][2] <= points[1][2] else choices[1]
            else:
                selected = choices[0]
            self.add('S-F025', key, (selected,), '按顺序版固定选定合格弯头两端F；两个均合格时按各第一道口标高选较低者，等高选第一个')

    def _ordinary_adjustment_runs(self):
        """Group connected main runs by axis; reducers may offset parallel axes."""
        model = self.model
        edges, vectors, edge_kinds = [], [], []
        straight_types = {'pipe','flange','reducer','concentric_reducer','eccentric_reducer','valve','instrument','coupling'}
        reducer_types = {'reducer','concentric_reducer','eccentric_reducer'}
        direction_cosine = np.cos(np.radians(3.))
        raw_edges = {}

        def straight_ends(part):
            ends = list(part.welds)
            if part.kind == 'pipe' and len(ends) > 2:
                ends = [i for i in ends if (model.other_part(i,part.key) is None or model.other_part(i,part.key).kind!='branch_outlet')]
                if len(ends) > 2:
                    maximum = max(float(model.rows[i]['公称直径']) for i in ends)
                    ends = [i for i in ends if float(model.rows[i]['公称直径']) == maximum]
            return ends

        for key, part in sorted(model.parts.items()):
            if part.kind not in straight_types | {'tee'}:
                continue
            if key in model.source_parts and part.kind in straight_types and not model.source_parts[key].get('inline',True):
                continue
            ends = straight_ends(part)
            if part.kind == 'tee':
                if len(ends)==3 and all(model.points[i] is not None for i in ends):
                    identified, basis = self._tee_ends(key, ends)
                    if identified is None:
                        self.warnings.append(dict(kind='adjustment_tee_main_ambiguous',material=key,welds=ends,reason=basis))
                        continue
                    # Same main-pair identification as S-F003; never join the branch port.
                    ends = list(identified[:2])
                elif len(ends)==2 and all(model.points[i] is not None for i in ends):
                    pass  # Confirm both adjacent axes after building material edges.
                else:
                    self.warnings.append(dict(kind='adjustment_tee_main_unconfirmed',material=key,welds=ends))
                    continue
            if len(ends) != 2 or model.scope[ends[0]] != model.scope[ends[1]] or any(model.points[i] is None for i in ends):
                continue
            vector = np.array(model.points[ends[1]])-model.points[ends[0]]
            length = float(np.linalg.norm(vector))
            if length <= 50:
                continue
            raw_edges[key] = (tuple(ends),vector/length)

        def external_pipe_axis(index, blocked_key):
            """Follow inline materials to a real pipe; never infer an axis from a reducer offset."""
            current, arrived = index, blocked_key
            visited, supporting_axes = set(), []
            scope = model.scope[index]
            while (current,arrived) not in visited:
                visited.add((current,arrived))
                other = model.other_part(current,arrived)
                if other is None or other.key not in raw_edges:
                    return None
                ends,axis = raw_edges[other.key]
                if current not in ends or any(model.scope[i]!=scope for i in ends):
                    return None
                if other.kind == 'pipe':
                    return axis if all(abs(float(np.dot(axis,a)))>=direction_cosine for a in supporting_axes) else None
                if other.kind not in reducer_types:
                    supporting_axes.append(axis)
                current = next(i for i in ends if i!=current)
                arrived = other.key
            return None

        resolved_axes = {key:axis for key,(_,axis) in raw_edges.items()}
        for key,(ends,axis) in sorted(raw_edges.items()):
            if model.parts[key].kind not in reducer_types:
                continue
            axes = [external_pipe_axis(i,key) for i in ends]
            known = [a for a in axes if a is not None]
            if len(known)==2:
                dot = float(np.dot(known[0],known[1]))
                if abs(dot)<direction_cosine:
                    self.warnings.append(dict(kind='adjustment_reducer_axis_mismatch',material=key,welds=ends))
                    del resolved_axes[key]
                    continue
                preferred = known[0]+(known[1] if dot>=0 else -known[1])
                resolved_axes[key] = preferred/np.linalg.norm(preferred)
            else:
                # Sequential principle: prefer an actual pipe, then use the fitting's endpoints.
                resolved_axes[key] = known[0] if known else axis
                self.warnings.append(dict(kind='adjustment_reducer_axis_fallback',material=key,welds=ends,
                    basis='one_pipe_axis' if known else 'fitting_end_coordinates'))

        def confirms_inline_axis(index, tee_key, axis):
            other = model.other_part(index,tee_key)
            if other is None or other.kind not in straight_types or other.key not in resolved_axes:
                return False
            return abs(float(np.dot(resolved_axes[other.key],axis)))>=direction_cosine

        for key,(ends,axis) in sorted(raw_edges.items()):
            if key not in resolved_axes:
                continue
            part = model.parts[key]
            axis = resolved_axes[key]
            if part.kind=='tee' and len(part.welds)==2:
                if not all(confirms_inline_axis(i,key,axis) for i in ends):
                    self.warnings.append(dict(kind='adjustment_tee_main_unconfirmed',material=key,welds=ends))
                    continue
            edges.append(ends); vectors.append(axis); edge_kinds.append(part.kind)
        for link in (model.source_context or {}).get('assembly_links',[]):
            edges.append((link['weld_a'],link['weld_b']))
            vectors.append(np.array(link['axis']));edge_kinds.append('source_assembly')
        unions = DisjointSet(len(edges))
        incident = defaultdict(list)
        for n,edge in enumerate(edges):
            for i in edge:
                incident[i].append(n)
        for items in incident.values():
            for a,b in combinations(items,2):
                if abs(float(np.dot(vectors[a],vectors[b]))) >= direction_cosine:
                    unions.union(a,b)
        groups, group_axes = [], {}
        for edge_ids in unions.groups():
            members = tuple(sorted({i for n in edge_ids for i in edges[n]}))
            groups.append(members)
            pipe_edges = [n for n in edge_ids if edge_kinds[n]=='pipe']
            group_axes[members] = vectors[pipe_edges[0] if pipe_edges else edge_ids[0]]
        for members in sorted(set(groups)):
            if len(members)<2:
                continue
            eligible = [i for i in members if i not in self.adjustment_exempt and
                        number(model.rows[i]['公称直径']) is not None and float(model.rows[i]['公称直径'])>0]
            if not eligible:
                continue
            candidates = [i for i in eligible if any(model.kind(i,s)=='pipe' for s in (1,2))] or eligible
            if abs(float(group_axes[members][2]))>=direction_cosine:
                target = min(candidates,key=lambda i:(abs(model.points[i][2]-1300.),i))
            else:
                target = min(candidates,key=lambda i:(*model.points[i],i))
            self.add('S-F016', ('ordinary',members), ((target,),),
                '普通实际同向连续段至少留一道F方便现场修改；已有该段F时不重复加口',
                watch=members,phase='adjustment',kind='ordinary_run',ends=members)

    def _local_elbow_adjustment_substitutions(self):
        """Keep original runs and candidates; allow one directly adjacent elbow F.

        Sources prove the exact two elbow ports and the pipe main endpoint on
        each side. A pipe may also have outlet welds: those are not endpoints
        and are never used as substitute fields. No range union or traversal.
        """
        model = self.model
        context = model.source_context
        if context is None:
            return
        provenance = context.get('weld_provenance', [])
        globals_ = context.get('global_indices')
        local = {g: i for i, g in enumerate(globals_)} if globals_ is not None else None
        def point_key(p):
            return tuple(round(float(v), 3) for v in p)
        def confirmed_role(fact, kind):
            evidence = fact.get('type_evidence', {})
            return (fact.get('kind') == kind and evidence.get('geometry_role') == kind
                    and not evidence.get('source_conflict') and not evidence.get('skey_conflict'))
        def local_welds(fact):
            welds = fact.get('welds', [])
            if local is None:
                return set(welds)
            if any(i not in local for i in welds):
                return set()
            return {local[i] for i in welds}
        opposite = defaultdict(set)
        def reject(key, welds, reason):
            self.adjustment_substitution_rejections.append(dict(elbow=list(key),welds=list(welds),reason=reason))
        for key, part in sorted(model.parts.items()):
            if part.kind != 'elbow' or len(part.welds) != 2:
                continue
            a, b = part.welds
            fact = model.source_parts.get(key, {})
            if (model.scope[a] != model.scope[b] or self.alias.find(a) == self.alias.find(b)
                    or not confirmed_role(fact, 'elbow') or local_welds(fact) != {a, b}):
                reject(key, (a,b), 'elbow_identity_role_scope_or_index_unconfirmed')
                continue
            ports = fact.get('ports', [])
            if len(ports) != 2 or any(p.get('tap') for p in ports):
                reject(key, (a,b), 'elbow_ports_incomplete_or_branched')
                continue
            port_points = [point_key(p['point']) for p in ports]
            if len(set(port_points)) != 2:
                reject(key, (a,b), 'elbow_port_positions_not_unique')
                continue
            matched_ports = []
            connection_evidence = []
            for i in (a, b):
                pipe = model.other_part(i, key)
                if pipe is None or pipe.kind != 'pipe' or i >= len(provenance):
                    break
                pipe_fact = model.source_parts.get(pipe.key, {})
                source = provenance[i]
                if (not confirmed_role(pipe_fact, 'pipe') or i not in local_welds(pipe_fact)
                        or source.get('source_status') != 'bound'
                        or {tuple(k) for k in source.get('materials', [])} != {key, pipe.key}):
                    break
                connection_points = source.get('connection_points', [])
                basis = 'source_connection_points'
                if (not connection_points and source.get('origin') == 'missing_weld_joint'
                        and source.get('point') is not None):
                    # This is an existing normalized weld, not a new inferred cut.
                    # Its point must exactly match both source material endpoints.
                    connection_points = [source['point']]
                    basis = 'existing_normalized_joint_exact_shared_port'
                connections = {point_key(p) for p in connection_points}
                matches = set(port_points) & connections
                pipe_ends = {point_key(p['point']) for p in pipe_fact.get('ports', [])
                             if p.get('role') == 'END-POINT' and not p.get('tap')}
                if len(matches) != 1 or not (pipe_ends & connections):
                    break
                matched_ports.append(next(iter(matches)))
                connection_evidence.append(basis)
            if len(matched_ports) != 2 or len(set(matched_ports)) != 2:
                reject(key, (a,b), 'main_pipe_port_binding_unconfirmed_or_not_pipe_elbow_pipe')
                continue
            opposite[a].add(b); opposite[b].add(a)
            self.adjustment_substitution_audit.append(dict(elbow=list(key), welds=[a, b],
                source_port_points=matched_ports, source_file=fact.get('source_file'),
                connection_evidence=connection_evidence,
                scope=list(model.scope[a]), basis='bound_main_pipe_ports_of_same_elbow'))
        for n, requirement in enumerate(self.requirements):
            if requirement.rule != 'S-F016' or requirement.kind != 'ordinary_run':
                continue
            external = tuple(sorted({j for i in requirement.ends if i not in self.adjustment_exempt
                                     for j in opposite[i]} - set(requirement.ends)))
            if external:
                self.requirements[n] = replace(requirement, external=external,
                    watch=tuple(sorted(set(requirement.watch) | set(external))),
                    reason=requirement.reason + '；可由同一已确认弯头另一端的实际F局部替代，不跨第二只弯头传递')

    def _interface_paths(self):
        model = self.model
        if model.source_context is not None:
            paths,self.interface_path_audit=equipment_interface_paths(model,
                model.source_context.get('equipment_first_weld_requirements',[]))
            for record in self.interface_path_audit:
                if record['status'] not in ('confirmed','branch_link_confirmed'):
                    self.warnings.append(dict(kind='equipment_interface_path_unconfirmed',**record))
            for record in paths:
                ends,path=record['ends'],record['path']
                self.add('S-F031',(record['unit'],record['line'],record['device'],*ends),
                    tuple((i,) for i in record['candidates']),
                    '同设备两个已确认接口的首道实际焊口之间含预制焊口时，内部须保留可修口F',
                    watch=path,phase='adjustment',kind='fixed_path',ends=ends)
                for i in path:
                    if i not in ends:self.hints[i].add('S-F021-1')
        for (unit,line), indices in sorted(model.by_scope.items()):
            allowed = set(indices)
            devices = defaultdict(set)
            for device,p in self.device_ports.get(line, []):
                for i in indices:
                    if model.points[i] is not None and tuple(round(v) for v in model.points[i]) == p and i in self.hard:
                        devices[i].add(device)
            for a,b in combinations(sorted(devices),2):
                if model.points[a] == model.points[b]:
                    continue
                path = model.shortest_path(a,b,allowed)
                if not path:
                    self.warnings.append(dict(kind='device_path_not_connected', line=line, ends=(a,b)))
                    continue
                candidates = tuple(i for i in path if i not in (a,b) and any(
                    model.kind(i,s)=='pipe' and model.side_part(i,s) is not None and model.side_part(i,s).length is not None for s in (1,2)))
                for rule in (['S-F016'] if self.policy.adjustment_mode=='fixed_interfaces_actual_path' else []) + (['S-F031'] if model.source_context is None and devices[a] & devices[b] else []):
                    self.add(rule, (unit,line,a,b), tuple((i,) for i in candidates),
                        '两个已知设备固定接口之间含预制焊口的实际路径需保留可修口连接', watch=path, phase='adjustment', kind='fixed_path', ends=(a,b))
                for i in path:
                    if i not in (a,b):
                        self.hints[i].add('S-F021-1')
