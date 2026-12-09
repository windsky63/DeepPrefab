"""Rule/review iterations, all state writes centralized and independently checked."""
import hashlib
import json
import time
from dataclasses import asdict

import numpy as np

from .planning import Planner
from .validation import Validator


class Solver:
    def __init__(self, model, rules, policy):
        self.model, self.rules, self.policy = model, rules, policy
        self.validator = Validator(model, rules, policy)
        self.planner = Planner(self.validator)
        self.state = np.ones(model.n, dtype=bool)
        for i in rules.hard:
            self.state[list(rules.aliases[i])] = False
        self.history, self.events = [], []
        self.status = 'max_rounds'
        self.unresolved = []
        self.last_snapshot_state = self.state.copy()

    def _record_changes(self, before, after, round_no, phase, region, reason):
        for idx in np.flatnonzero(before != after):
            self.events.append(dict(round=round_no, phase=phase, region=region, index=int(idx),
                line=self.model.scope[idx][1], weld=str(self.model.rows[idx]['焊点编号']),
                before='S' if before[idx] else 'F', after='S' if after[idx] else 'F', reason=reason))

    def solve(self, on_round=None):
        seen, previous = {}, None
        for round_no in range(1, self.policy.max_rounds+1):
            started = time.perf_counter()
            before_round = self.state.copy()
            unresolved = []
            heartbeat = time.perf_counter()
            print(f'START ROUND {round_no} dependency_regions={len(self.validator.regions)}', flush=True)
            for region_id, members in enumerate(self.validator.regions):
                before = self.state
                repaired, violations, added = self.planner.repair(before, region_id)
                self._record_changes(before, repaired, round_no, 'requirements_and_joint_split', region_id,
                    '统一修复当前局部、几何和调节要求')
                self.state = repaired
                if violations:
                    unresolved.extend(violations)
                    continue
                optimized = self.planner.optimize_region(self.state, region_id)
                # Planner bugs must not silently create an invalid committed state.
                errors = self.validator.check_region(optimized, region_id)
                if errors:
                    raise RuntimeError('Optimizer committed an invalid plan: ' + errors[0].key)
                self._record_changes(self.state, optimized, round_no, 'review_restore_or_swap', region_id,
                    '原要求及所有受影响要求通过后，按最终现场寸径接受恢复/换口')
                self.state = optimized
                if time.perf_counter() - heartbeat >= 20:
                    print(f'ROUND {round_no} REGION {region_id+1}/{len(self.validator.regions)} probes={self.planner.probes}', flush=True)
                    heartbeat = time.perf_counter()
            self.unresolved = self.validator.all_violations(self.state)
            active = [r.key for r in self.rules.requirements if r.evaluate(self.state) is not None]
            signature = hashlib.sha256(self.state.tobytes() + json.dumps(active, ensure_ascii=False).encode()).hexdigest()
            if signature == previous:
                self.status = 'stable' if not self.unresolved else 'conflict'
            elif signature in seen:
                self.status = 'cycle_detected'
            prefab = float(self.model.weights[self.state].sum())
            row = dict(round=round_no, rate=prefab/float(self.model.weights.sum()), prefab_inches=prefab,
                prefab_count=int(self.state.sum()), changed_since_previous_review=None if previous is None else int(np.count_nonzero(self.state != before_round)),
                unresolved_constraints=len(self.unresolved), signature=signature,
                seconds=round(time.perf_counter()-started, 3), evaluation_probes=self.planner.probes)
            self.history.append(row)
            if on_round:
                on_round(self, round_no)
            print(f"ROUND {round_no} rate={row['rate']:.6%} changed={row['changed_since_previous_review']} constraints={len(self.unresolved)} status={self.status}", flush=True)
            seen[signature], previous = round_no, signature
            if self.status in ('stable','conflict','cycle_detected'):
                break
        return self

    def reason_ledger(self):
        """Current-state proofs for every F; history is reported separately."""
        ledger = []
        by_group = {}
        for i, row in enumerate(self.model.rows):
            causes = []
            if not self.state[i]:
                if i in self.rules.hard:
                    causes = [dict(cause, key=f"fixed:{i}:{cause['rule']}") for cause in self.rules.hard[i]]
                else:
                    group = self.rules.aliases[i]
                    if group not in by_group:
                        trial = self.state.copy()
                        trial[list(group)] = True
                        by_group[group] = self.validator.check_change(trial, group)
                    causes = [dict(rule=v.rule, reason=v.reason, key=v.key, basis='current_state_requirement')
                              for v in by_group[group]]
                if not causes:
                    causes = [dict(rule='S-F000', reason='配置搜索邻域/轮数内尚未完成的冗余现场候选',
                                   key=f'pending:{i}', basis='search_pending')]
            else:
                hints = self.rules.hints.get(i, set())
                label = next((rule for rule in ['S-F022-R','S-F021-1','S-F021','S-F020','S-F019','S-F003','S-F010-2'] if rule in hints), None)
                if label is None:
                    label = 'S-F002' if row['单位1']=='个' and row['单位2']=='个' else 'S-F000'
                causes = [dict(rule=label, reason='当前已实现要求全部满足，候选提示不直接覆盖S/F', key='eligible:'+str(i), basis='prefab_eligible')]
            unique = {(c['rule'], c['reason'], c['key']): c for c in causes}
            for cause in unique.values():
                ledger.append(dict(index=i, unit=self.model.scope[i][0], line=self.model.scope[i][1],
                    weld=str(row['焊点编号']), sf='S' if self.state[i] else 'F', inches=float(self.model.weights[i]), **cause))
        return ledger

    def verification(self):
        violations = self.validator.all_violations(self.state)
        return dict(status=self.status, stable=self.status=='stable', implemented_constraints_passed=not violations,
            unresolved=[asdict(v) for v in violations], input_quality_warnings=self.rules.warnings,
            engineering_validation='仅验证已实现的暂定策略；不等于实体外形、修口余量、焊接可达性及施工审核通过',
            search='有限恢复与最多3个替代切口/每候选；非全局最优证明',
            policy=self.policy.to_dict(), rounds=self.history)
