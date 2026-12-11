"""Feasibility repair and bounded transactional restoration / cut replacement."""
import numpy as np


class Planner:
    def __init__(self, validator):
        self.validator = validator
        self.model = validator.model
        self.policy = validator.policy
        self.probes = 0
        self.plan_records = []

    def proposals(self, state, violations, pinned=()):
        pinned = set(pinned)
        candidates = {}
        for violation in violations:
            choices = list(violation.repairs)
            if violation.component and len(choices) > self.policy.cut_candidates:
                ordered = sorted(choices, key=lambda c: (sum(self.model.weights[i] for i in c), c))
                half = max(1, self.policy.cut_candidates // 2)
                spread = [choices[int(k)] for k in np.linspace(0, len(choices)-1, half)]
                choices = ordered[:half] + spread
            for rank, choice in enumerate(choices):
                expanded = self.validator.expand(choice)
                if expanded & pinned:
                    continue
                change = tuple(sorted(i for i in expanded if state[i]))
                if change:
                    candidates[change] = min(candidates.get(change, rank), rank)
        return sorted(candidates, key=lambda c: (sum(self.model.weights[i] for i in c), len(c), candidates[c], c))

    def repair(self, state, region_id, pinned=(), budget=None):
        """Only introduces F. Return a feasible state or an explicit unresolved list."""
        state = state.copy()
        limit = len(self.validator.regions[region_id]) if budget is None else budget
        added = []
        for _ in range(max(0, limit)):
            violations = self.validator.check_region(state, region_id)
            if not violations:
                return state, (), added
            seed = max(violations, key=lambda v: (len(v.component), v.measure, v.key))
            relevant = [v for v in violations if v.component and v.component == seed.component] if seed.component else [seed]
            proposals = self.proposals(state, relevant, pinned)
            if not proposals:
                return state, violations, added
            best = None
            for rank, proposal in enumerate(proposals):
                trial = state.copy()
                trial[list(proposal)] = False
                remaining = self.validator.check_region(trial, region_id)
                self.probes += 1
                score = (self.validator.repair_score(remaining),
                    float(self.model.weights[list(proposal)].sum()), len(proposal), rank, proposal)
                if best is None or score < best[0]:
                    best = score, trial, proposal
            _, state, change = best
            added.extend(change)
        return state, self.validator.check_region(state, region_id), added

    def restore_sweep(self, state, region_id, pinned=()):
        state = state.copy()
        restored = []
        seen = set()
        fields = sorted((i for i in self.validator.regions[region_id] if not state[i] and i not in self.validator.rules.hard),
                        key=lambda i: (-self.model.weights[i], i))
        for idx in fields:
            group = self.validator.rules.aliases[idx]
            if group in seen or any(i in self.validator.rules.hard for i in group):
                continue
            seen.add(group)
            if all(state[i] for i in group):
                continue
            trial = state.copy()
            trial[list(group)] = True
            self.probes += 1
            if not self.validator.check_change(trial, group):
                state = trial
                restored.extend(group)
        return state, restored

    def optimize_region(self, state, region_id):
        """Accepted plans are feasible and strictly improve weighted field cost/count."""
        state, _ = self.restore_sweep(state, region_id)
        candidates = sorted((i for i in self.validator.regions[region_id]
            if not state[i] and i not in self.validator.rules.hard), key=lambda i: (-self.model.weights[i], i))
        seen = set()
        for idx in candidates:
            group = self.validator.rules.aliases[idx]
            if group in seen or any(i in self.validator.rules.hard for i in group) or all(state[i] for i in group):
                continue
            seen.add(group)
            original_state = state
            base_score = self.validator.objective(original_state, region_id)
            trial = original_state.copy()
            trial[list(group)] = True
            violations = self.validator.check_change(trial, group)
            proposals = self.proposals(trial, violations, pinned=group)[:self.policy.swap_alternatives]
            best, best_score = (trial, self.validator.objective(trial, region_id)) if not violations else (original_state, base_score)
            for proposal in proposals:
                alternative = trial.copy()
                alternative[list(proposal)] = False
                alternative, unresolved, repairs = self.repair(alternative, region_id, pinned=group,
                    budget=self.policy.max_swap_repairs)
                if unresolved:
                    continue
                alternative, extra = self.restore_sweep(alternative, region_id, pinned=group)
                if self.validator.check_region(alternative, region_id):
                    continue
                score = self.validator.objective(alternative, region_id)
                if score < best_score:
                    best, best_score = alternative, score
            if best is not original_state:
                changed = np.flatnonzero(best != original_state)
                self.plan_records.append(dict(region=region_id, restored_candidate=idx,
                    before_inches=base_score[0], after_inches=best_score[0],
                    before_fields=base_score[1], after_fields=best_score[1],
                    actual_to_field=','.join(map(str, changed[~best[changed]])),
                    actual_to_prefab=','.join(map(str, changed[best[changed]]))))
                state = best
        return state
