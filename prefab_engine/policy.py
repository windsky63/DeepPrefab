"""Explicit provisional construction policy, independent from solver ordering."""
from dataclasses import dataclass, asdict
import json
import math
from pathlib import Path


@dataclass(frozen=True)
class Policy:
    plane_check_enabled: bool = True
    include_source_endpoints_in_geometry: bool = True
    plane_tolerance_mm: float = .1
    transport_max_mm: float = 12000.
    transport_second_mm: float = 2500.
    folded_length_max_m: float = 15.
    slope_coordinate_tolerance_mm: float = 1.
    external_table_coordinate_tolerance_mm: float = .02
    source_length_margin_ratio: float = .05
    straight_pair_limit_m: float = 11.
    minimum_prefab_welds_for_geometry: int = 1
    jacket_match_mm: float = 130.
    max_rounds: int = 6
    cut_candidates: int = 16
    swap_alternatives: int = 3
    max_swap_repairs: int = 8
    adjustment_mode: str = 'ordinary_actual_straight_runs'
    local_elbow_adjustment_substitution: bool = True
    device_multiport_mode: str = 'interface_path'

    @classmethod
    def load(cls, path=None):
        data = json.loads(Path(path).read_text(encoding='utf-8')) if path else {}
        if {'small_diameter_mm','small_prefab','small_split_mode'} & data.keys():
            raise ValueError('Diameter-specific policies were removed; all diameters use the same construction rules')
        result = cls(**data)
        if type(result.plane_check_enabled) is not bool:
            raise ValueError('plane_check_enabled must be a JSON boolean')
        if type(result.include_source_endpoints_in_geometry) is not bool:
            raise ValueError('include_source_endpoints_in_geometry must be a JSON boolean')
        if type(result.local_elbow_adjustment_substitution) is not bool:
            raise ValueError('local_elbow_adjustment_substitution must be a JSON boolean')
        if result.straight_pair_limit_m != 11:
            raise ValueError('The confirmed >11m straight-pipe connection constraint must remain unchanged')
        if result.adjustment_mode not in ('fixed_interfaces_actual_path','ordinary_actual_straight_runs') or result.device_multiport_mode != 'interface_path':
            raise ValueError('Unsupported construction-policy mode; implement and validate before using it')
        if result.minimum_prefab_welds_for_geometry != 1:
            raise ValueError('This architecture checks every complete prefab component, including one-weld components')
        positive=(result.plane_tolerance_mm, result.transport_max_mm, result.transport_second_mm,
                  result.folded_length_max_m, result.jacket_match_mm, result.external_table_coordinate_tolerance_mm, result.cut_candidates,
                  result.swap_alternatives, result.max_swap_repairs)
        if any(not math.isfinite(v) or v <= 0 for v in positive) or result.max_rounds < 2:
            raise ValueError('Invalid non-positive tolerance/search budget or fewer than two comparison rounds')
        if any(type(v) not in (int,float) or not math.isfinite(v) or v<0
               for v in (result.slope_coordinate_tolerance_mm,result.source_length_margin_ratio)):
            raise ValueError('Slope tolerance and source-length margin must be finite non-negative numbers')
        return result

    def to_dict(self):
        return asdict(self)
