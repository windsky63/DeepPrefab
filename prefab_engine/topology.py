"""Actual material connectivity, boundary expansion and cached component geometry."""
from collections import defaultdict, deque
import math

import numpy as np
import pandas as pd

from .domain import Part, Geometry
from .materials import classify_component, material_matches
from .policy import Policy
from .source_dimensions import apply_source_dimensions


def precise_kind(description, code):
    for kind in ('eccentric_reducer', 'concentric_reducer'):
        if material_matches(description, code, kind):
            return kind
    return classify_component(description, code)


def clean(value):
    return '' if pd.isna(value) else str(value).strip()


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def point(value):
    try:
        values = tuple(float(x.strip()) for x in str(value).strip('() ').split(','))
        return values if len(values) == 3 and all(math.isfinite(x) for x in values) else None
    except (ValueError, TypeError):
        return None


class Topology:
    def __init__(self, frame, source_context=None, policy=None):
        self.source_context = source_context
        self.source_parts = {(c['unit'],c['id']):c for c in (source_context or {}).get('components',[])}
        self.frame = frame.reset_index(drop=True).copy()
        self.rows = self.frame.to_dict('records')
        self.n = len(frame)
        self.weights = self.frame['英制'].to_numpy(dtype=float)
        self.points = tuple(point(row['焊点位置']) for row in self.rows)
        self.scope = tuple((clean(row['单元号']), clean(row['管线号'])) for row in self.rows)
        self.parts_by_weld = []
        occurrences = defaultdict(list)
        for i, row in enumerate(self.rows):
            keys = []
            for side in (1, 2):
                code = clean(row[f'材料唯一码{side}'])
                if code and code != '-':
                    key = (self.scope[i][0], code)
                    keys.append(key)
                    occurrences[key].append((i, side))
            self.parts_by_weld.append(tuple(dict.fromkeys(keys)))
        self.parts = {}
        self.quality = []
        self.adjacency = [set() for _ in range(self.n)]
        for key, entries in occurrences.items():
            welds = tuple(sorted({i for i, _ in entries}))
            fact = self.source_parts.get(key)
            kinds = [fact['kind'] if fact is not None else precise_kind(self.rows[i][f'描述{s}'], key[1]) for i, s in entries]
            kind = next((kind for kind in kinds if kind != 'other'), 'other')
            lengths, folds = [], []
            for i, side in entries:
                row = self.rows[i]
                quantity = number(row[f'数量{side}'])
                unit = clean(row[f'单位{side}'])
                diameter = number(row['公称直径'])
                if kind == 'pipe' and unit == '米' and quantity is not None and quantity > 0:
                    lengths.append(quantity)
                if unit == '个' and diameter is not None and diameter > 0:
                    folds.append(.005 * diameter)
                elif quantity is not None and quantity >= 0:
                    folds.append(quantity)
            length = max(lengths) if lengths else None
            if fact is not None and kind=='pipe':
                length = fact.get('length_m')
            points = [self.points[i] for i in welds if self.points[i] is not None]
            coordinate_length = max((float(np.linalg.norm(np.array(a)-b))/1000 for a in points for b in points), default=0.)
            if kind == 'pipe' and length is None and coordinate_length > 0:
                length = coordinate_length
                self.quality.append(dict(kind='pipe_length_from_end_coordinates', material=key, welds=welds))
            elif kind == 'pipe' and length is not None and coordinate_length > 0 and abs(coordinate_length-length) > .05:
                self.quality.append(dict(kind='pipe_length_mismatch', material=key, table_m=length, coordinate_m=coordinate_length))
            folded = max(folds) if folds else None
            if kind == 'pipe':
                folded = length
            self.parts[key] = Part(key, kind, welds, length, folded)
            if len(set(kind for kind in kinds if kind != 'other')) > 1:
                self.quality.append(dict(kind='material_type_conflict', material=key, welds=welds))
            for i in welds:
                self.adjacency[i].update(j for j in welds if j != i)
        self.dimension_records=apply_source_dimensions(self,policy or Policy()) if source_context is not None else []
        self.adjacency = tuple(frozenset(items) for items in self.adjacency)
        self.geometry_cache = {}
        self.by_scope = defaultdict(list)
        for i, scope in enumerate(self.scope):
            self.by_scope[scope].append(i)

    def kind(self, i, side):
        row = self.rows[i]
        fact = self.source_parts.get((self.scope[i][0],clean(row[f'材料唯一码{side}'])))
        if fact is not None:
            return fact['kind']
        return precise_kind(row[f'描述{side}'], row[f'材料唯一码{side}'])

    def side_part(self, i, side):
        code = clean(self.rows[i][f'材料唯一码{side}'])
        return self.parts.get((self.scope[i][0], code))

    def other_part(self, i, key):
        keys = self.parts_by_weld[i]
        other = [part for part in keys if part != key]
        return self.parts[other[0]] if len(other) == 1 else None

    def components(self, state, region):
        remaining = {i for i in region if state[i]}
        result = []
        while remaining:
            first = min(remaining)
            remaining.remove(first)
            core, pending = {first}, [first]
            while pending:
                i = pending.pop()
                adjacent = self.adjacency[i] & remaining
                remaining.difference_update(adjacent)
                core.update(adjacent)
                pending.extend(adjacent)
            result.append(frozenset(core))
        return result

    def geometry(self, core, include_source_endpoints=True):
        key = frozenset(core)
        cache_key = (key, include_source_endpoints)
        if cache_key in self.geometry_cache:
            return self.geometry_cache[cache_key]
        parts = {part for i in core for part in self.parts_by_weld[i]}
        full = set(core)
        for part in parts:
            full.update(self.parts[part].welds)
        missing = any(self.points[i] is None for i in full)
        plane, spans = None, None
        if not missing:
            source_points = ([p['point'] for key in parts for p in self.source_parts.get(key,{}).get('ports',[])]
                             if include_source_endpoints else [])
            points = np.unique(np.array([self.points[i] for i in sorted(full)] + source_points), axis=0)
            spans = tuple(sorted(float(value) for value in np.ptp(points, axis=0)))
            plane = 0.
            if len(points) > 3:
                centered = points - points.mean(axis=0)
                _, _, directions = np.linalg.svd(centered, full_matrices=False)
                plane = float(np.max(np.abs(centered @ directions[-1])))
        lengths = [self.parts[part].folded_length for part in sorted(parts)]
        length = None if any(value is None for value in lengths) else sum(lengths)
        result = Geometry(tuple(sorted(core)), tuple(sorted(full)), missing, plane, spans, length)
        if len(self.geometry_cache) >= 50000:
            self.geometry_cache.clear()
        self.geometry_cache[cache_key] = result
        return result

    def shortest_path(self, start, end, allowed):
        pending, previous = deque([start]), {start: None}
        while pending:
            i = pending.popleft()
            if i == end:
                path = []
                while i is not None:
                    path.append(i)
                    i = previous[i]
                return tuple(reversed(path))
            for j in sorted(self.adjacency[i]):
                if j in allowed and j not in previous:
                    previous[j] = i
                    pending.append(j)
        return ()
