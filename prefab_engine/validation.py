"""Single source of truth for applicable constraints; no priority by rule labels."""
from collections import defaultdict

import numpy as np

from .domain import DisjointSet, Violation


class Validator:
    def __init__(self, model, rules, policy):
        self.model, self.rules, self.policy = model, rules, policy
        dependencies = DisjointSet(model.n)
        for part in model.parts.values():
            for i in part.welds[1:]:
                dependencies.union(part.welds[0], i)
        for requirement in rules.requirements:
            for i in requirement.watch[1:]:
                dependencies.union(requirement.watch[0], i)
        for group in rules.alias.groups():
            for i in group[1:]:
                dependencies.union(group[0], i)
        self.regions = dependencies.groups()
        self.region_by_weld = {i: n for n, region in enumerate(self.regions) for i in region}
        self.requirements_by_region = defaultdict(list)
        self.requirements_by_weld = defaultdict(set)
        for n, requirement in enumerate(rules.requirements):
            if not requirement.watch:
                continue
            region = self.region_by_weld[requirement.watch[0]]
            self.requirements_by_region[region].append(n)
            for i in requirement.watch:
                self.requirements_by_weld[i].add(n)

    def expand(self, indices):
        return frozenset(j for i in indices for j in self.rules.aliases[i])

    def geometry_violations(self, core):
        if not core:
            return []
        geometry = self.model.geometry(core, include_source_endpoints=self.policy.include_source_endpoints_in_geometry)
        key = ','.join(map(str, geometry.core))
        candidates = tuple((i,) for i in geometry.core)
        result = []
        if geometry.missing:
            data_rule = 'S-F013' if self.policy.plane_check_enabled else 'S-F018'
            result.append(Violation(data_rule+':data:'+key, data_rule, '完整预制组件及边界坐标不足，无法核实几何及运输跨度',
                geometry.full, (geometry.core,), component=geometry.core))
            return result
        if self.policy.plane_check_enabled and geometry.plane_error > self.policy.plane_tolerance_mm:
            result.append(Violation('S-F013:'+key, 'S-F013', '完整组件不共面（包含边界现场口及斜平面）',
                geometry.full, candidates, geometry.plane_error / self.policy.plane_tolerance_mm, geometry.core))
        if geometry.spans[-1] >= self.policy.transport_max_mm or geometry.spans[-2] >= self.policy.transport_second_mm:
            score = max(geometry.spans[-1] / self.policy.transport_max_mm,
                        geometry.spans[-2] / self.policy.transport_second_mm)
            result.append(Violation('S-F018:'+key, 'S-F018', '完整组件固定方向运输跨度超限',
                geometry.full, candidates, score, geometry.core))
        if geometry.length is None:
            result.append(Violation('S-F014:data:'+key, 'S-F014', '完整组件材料长度依据不足',
                geometry.full, (geometry.core,), component=geometry.core))
        elif geometry.length > self.policy.folded_length_max_m:
            result.append(Violation('S-F014:'+key, 'S-F014', '完整组件累计折算长度超过15米',
                geometry.full, candidates, geometry.length / self.policy.folded_length_max_m, geometry.core))
        return result

    def check_region(self, state, region_id):
        region = self.regions[region_id]
        violations = []
        for n in self.requirements_by_region[region_id]:
            violation = self.rules.requirements[n].evaluate(state)
            if violation is not None:
                violations.append(violation)
        for core in self.model.components(state, region):
            violations.extend(self.geometry_violations(core))
        return violations

    def check_change(self, state, changed):
        """The starting state must already be feasible; inspect every dependency touched by the move."""
        changed = self.expand(changed)
        for i in changed:
            if i in self.rules.hard and state[i]:
                return [Violation('fixed:'+str(i), self.rules.hard[i][0]['rule'],
                    '指定现场口或数据保护不可恢复', (i,), ((i,),))]
            if any(state[j] != state[i] for j in self.rules.aliases[i]):
                return [Violation('jacket:'+str(i), 'S-F024', '夹套配对S/F不一致', self.rules.aliases[i], ())]
        requirement_indices = {n for i in changed for n in self.requirements_by_weld[i]}
        violations = []
        for n in sorted(requirement_indices):
            violation = self.rules.requirements[n].evaluate(state)
            if violation is not None:
                violations.append(violation)
        seeds = {j for i in changed for j in self.model.adjacency[i]} | set(changed)
        visited = set()
        for first in sorted(seeds):
            if not state[first] or first in visited:
                continue
            core, pending = {first}, [first]
            while pending:
                i = pending.pop()
                adjacent = {j for j in self.model.adjacency[i] if state[j] and j not in core}
                core.update(adjacent)
                pending.extend(adjacent)
            visited.update(core)
            violations.extend(self.geometry_violations(frozenset(core)))
        return violations

    def all_violations(self, state):
        result = [v for r in range(len(self.regions)) for v in self.check_region(state, r)]
        for i in sorted(self.rules.hard):
            if state[i]:
                result.append(Violation('fixed:'+str(i), self.rules.hard[i][0]['rule'], '指定现场口未保留', (i,), ((i,),)))
        for group in self.rules.alias.groups():
            if len({bool(state[i]) for i in group}) != 1:
                result.append(Violation('jacket:'+str(group), 'S-F024', '夹套配对S/F不一致', group, (group,)))
        return result

    def objective(self, state, region_id):
        indices = np.array(self.regions[region_id], dtype=int)
        fields = indices[~state[indices]]
        return round(float(self.model.weights[fields].sum()), 8), len(fields)

    @staticmethod
    def repair_score(violations):
        # A temporary split may create two smaller bad pieces. Count bad S nodes,
        # not just piece count, so this can still be recognized as progress.
        bad = {i for v in violations for i in v.component}
        local = sum(not bool(v.component) for v in violations)
        return len(bad) + local, sum(min(v.measure, 1e6) for v in violations)
