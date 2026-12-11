"""Enrich an existing completed source result without rerunning or changing S/F."""
import argparse
from pathlib import Path
from prefab_engine.external_weld_table import enrich_workbook
from prefab_engine.policy import Policy

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--result', type=Path, required=True)
    parser.add_argument('--external-table', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--sheet', default=0)
    parser.add_argument('--policy', type=Path, default=Path(__file__).with_name('policy.json'))
    args = parser.parse_args()
    print(enrich_workbook(args.result, args.external_table, args.output, args.sheet,
                         Policy.load(args.policy).external_table_coordinate_tolerance_mm))
