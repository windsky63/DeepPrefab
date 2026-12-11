"""Immutable rule facts, requirements and violations. No S/F writes here."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Part:
    key: tuple
    kind: str
    welds: tuple
    length: float | None
    folded_length: float | None


@dataclass(frozen=True)
class Requirement:
    key: str
    rule: str
    phase: str
    watch: tuple
    choices: tuple
    reason: str
    kind: str = 'one_of'
    ends: tuple = ()
    external: tuple = ()

    def evaluate(self, state):
        choices = self.choices
        if self.kind in ('selected_cut','ordinary_run') and any(not state[i] for i in self.ends):
            return None
        if self.kind == 'ordinary_run' and any(not state[i] for i in self.external):
            return None  # Direct opposite welds only; never recurse through other requirements.
        if self.kind == 'fixed_path' and not any(state[i] for i in self.watch if i not in self.ends):
            return None
        if self.kind == 'outlet':
            if not state[self.ends[0]] or any(state[i] for i in self.external):
                return None
        elif self.kind == 'pipe_elbows':
            if not all(state[i] for i in self.ends) or not any(state[i] for i in self.external):
                return None
            choices = tuple((self.ends[p],) for p, i in enumerate(self.external) if state[i])
        if choices and any(all(not state[i] for i in choice) for choice in choices):
            return None
        return Violation(self.key, self.rule, self.reason, self.watch, choices)


@dataclass(frozen=True)
class Violation:
    key: str
    rule: str
    reason: str
    watch: tuple
    repairs: tuple
    measure: float = 1.0
    component: tuple = ()


@dataclass(frozen=True)
class Geometry:
    core: tuple
    full: tuple
    missing: bool
    plane_error: float | None
    spans: tuple | None
    length: float | None


class DisjointSet:
    def __init__(self, size):
        self.parent = list(range(size))

    def find(self, item):
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, first, second):
        first, second = self.find(first), self.find(second)
        if first != second:
            self.parent[max(first, second)] = min(first, second)

    def groups(self):
        result = {}
        for i in range(len(self.parent)):
            result.setdefault(self.find(i), []).append(i)
        return tuple(tuple(items) for items in result.values())
