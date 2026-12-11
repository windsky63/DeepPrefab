"""Optional post-solve metadata enrichment. Never feed external rows to the solver."""
from collections import Counter, defaultdict
import hashlib
import itertools
import json
import math
import re
from pathlib import Path
import shutil

import pandas as pd

from .output_labels import label_frame

COMMON = ('焊点编号', '管路等级', '热处理', '管道级别')
SIDED = ('材料唯一码', '壁厚系列', '材质')


def description_orders(row, external_row):
    """Compare two complete descriptions; blanks are never positive evidence."""
    def normalized(value):
        return re.sub(r'\s+', ' ', text(value)).upper()
    own = [normalized(row.get(f'描述{side}')) for side in (1, 2)]
    other = [normalized(external_row.get(f'描述{side}')) for side in (1, 2)]
    if not all(own + other):
        return []
    return [order for order in ((1, 2), (2, 1))
            if all(own[a-1] == other[b-1] for a, b in enumerate(order, 1))]


def text(value):
    return '' if pd.isna(value) else str(value).strip()


def coordinate(value):
    try:
        values = tuple(float(v.strip()) for v in str(value).strip().strip('()（）[]').replace('，', ',').split(','))
        return values if len(values) == 3 and all(math.isfinite(v) for v in values) else None
    except (ValueError, TypeError):
        return None


def unit(value):
    value = text(value)
    return value[:-2] if value.endswith('单元') else value


def enrich_frame(frame, external, tolerance=.02):
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError('Coordinate tolerance must be positive and finite (millimetres)')
    required = {'管线号', '焊点位置', '焊点编号'}
    if not required <= set(external):
        raise ValueError('External table missing columns: ' + str(sorted(required - set(external))))
    if frame.columns.duplicated().any() or external.columns.duplicated().any():
        raise ValueError('Duplicate column names are not supported')
    result = label_frame(frame).reset_index(drop=True)
    external = external.reset_index(drop=True)
    fields = list(COMMON) + [f'{base}{side}' for base in SIDED for side in (1, 2)]
    for field in fields:
        if field in result:
            result['源' + field] = result[field]
            result[field] = result[field].astype(object)
        if field in external:
            result['外部' + field] = None
    result['外部匹配状态'] = '未匹配'
    result['外部材料侧状态'] = None
    result['外部表行号'] = None
    buckets = defaultdict(list)
    def cell(p):
        return tuple(math.floor(v / tolerance) for v in p)
    points = [coordinate(v) for v in external['焊点位置']]
    for j, p in enumerate(points):
        if p is not None:
            buckets[(text(external.at[j, '管线号']), cell(p))].append(j)
    candidates = {}
    audits = []
    for i, row in result.iterrows():
        p = coordinate(row['焊点位置'])
        choices = []
        if p is not None:
            base_cell = cell(p)
            for offset in itertools.product((-1, 0, 1), repeat=3):
                for j in buckets.get((text(row['管线号']), tuple(a+b for a,b in zip(base_cell, offset))), []):
                    e = external.iloc[j]
                    if text(e.get('单元号')) and unit(e.get('单元号')) != unit(row.get('单元号')):
                        continue
                    if math.dist(p, points[j]) <= tolerance:
                        choices.append(j)
        candidates[i] = choices
        audits.append(dict(index=i,源焊点编号=row['焊点编号'],管线号=row['管线号'],
                           候选外部行号=','.join(str(j+2) for j in choices),状态='坐标无效' if p is None else '未匹配'))
    coordinate_uses = Counter(j for choices in candidates.values() for j in choices)
    for i, choices in list(candidates.items()):
        audits[i]['匹配依据'] = '管线及坐标'
        if len(choices) > 1 or any(coordinate_uses[j] > 1 for j in choices):
            candidates[i] = [j for j in choices if description_orders(result.iloc[i], external.iloc[j])]
            audits[i]['描述筛选外部行号'] = ','.join(str(j+2) for j in candidates[i])
            audits[i]['匹配依据'] = '管线及坐标后，两侧描述同序或反序完整匹配'
            if not candidates[i]:
                audits[i]['状态'] = '描述无法确认'
    uses = Counter(j for choices in candidates.values() for j in choices)
    matched = set()
    for i, choices in candidates.items():
        audit = audits[i]
        if not choices:
            result.at[i, '外部匹配状态'] = audit['状态']
            continue
        if len(choices) != 1 or uses[choices[0]] != 1:
            audit['状态'] = result.at[i, '外部匹配状态'] = '匹配冲突'
            continue
        j = choices[0]
        e, row = external.iloc[j], result.iloc[i]
        if text(e.get('公称直径')):
            try:
                valid_dn = math.isclose(float(e['公称直径']), float(row['公称直径']), abs_tol=.01, rel_tol=0)
            except (ValueError, TypeError):
                valid_dn = False
            if not valid_dn:
                audit['状态'] = result.at[i, '外部匹配状态'] = '口径冲突'
                continue
        matched.add(j)
        result.at[i, '外部表行号'] = j + 2
        audit['状态'] = result.at[i, '外部匹配状态'] = '唯一匹配'
        audit['坐标差毫米'] = math.dist(coordinate(row['焊点位置']), points[j])
        for field in fields:
            if field in external:
                result.at[i, '外部' + field] = e[field]
        for field in COMMON:
            if text(e.get(field)):
                result.at[i, field] = e[field]
        # A weld coordinate does not establish which material is side 1 or 2.
        def side_agrees(a, b):
            code_a, code_b = text(row.get(f'源材料唯一码{a}')), text(e.get(f'材料唯一码{b}'))
            if code_a and code_b and code_a == code_b:
                return True
            material_a, material_b = text(row.get(f'焊接材料{a}')), text(e.get(f'焊接材料{b}'))
            if material_a and material_b and material_a == material_b:
                return True
            pa, pb = coordinate(row.get(f'元件{a}坐标')), coordinate(e.get(f'元件{b}坐标'))
            return pa is not None and pb is not None and math.dist(pa, pb) <= tolerance
        mappings = [order for order in ((1, 2), (2, 1))
                    if all(side_agrees(a, b) for a, b in enumerate(order, 1))]
        description_mapping = description_orders(row, e)
        if len(description_mapping) == 1:
            # Two distinct descriptions establish the side order at this weld.
            # Contradictory unique material evidence remains unresolved.
            if len(mappings) != 1 or mappings == description_mapping:
                mappings = description_mapping
            else:
                mappings = []
        side_status = '两侧对应未确认'
        if len(mappings) == 1:
            side_status = '同序' if mappings[0] == (1, 2) else '反序'
            for a, b in enumerate(mappings[0], 1):
                for base in SIDED:
                    if text(e.get(f'{base}{b}')):
                        result.at[i, f'{base}{a}'] = e[f'{base}{b}']
        result.at[i, '外部材料侧状态'] = audit['材料侧状态'] = side_status
    external_audit = pd.DataFrame([dict(外部行号=j+2,焊点编号=r['焊点编号'],管线号=r['管线号'],
        状态='已匹配' if j in matched else ('坐标无效' if points[j] is None else '未回填')) for j,r in external.iterrows()])
    audit_frame = pd.DataFrame(audits)
    for col in result.columns:
        if col not in frame.columns and col not in audit_frame.columns:
            audit_frame[col] = result[col]
    return result, audit_frame, external_audit


def enrich_workbook(result_path, external_path, output_path, sheet=0, tolerance=.02):
    result_path, external_path, output_path = map(lambda p: Path(p).resolve(), (result_path, external_path, output_path))
    if output_path in (result_path, external_path) or output_path.exists():
        raise ValueError('Enrichment output must be a new file; source workbooks are preserved')
    external_hash = hashlib.sha256(external_path.read_bytes()).hexdigest()
    source_hash = hashlib.sha256(result_path.read_bytes()).hexdigest()
    frame = pd.read_excel(result_path, sheet_name=0)
    external = pd.read_excel(external_path, sheet_name=sheet, dtype=object)
    enriched, audit, external_audit = enrich_frame(frame, external, tolerance)
    if hashlib.sha256(external_path.read_bytes()).hexdigest() != external_hash:
        raise ValueError('External workbook changed while reading')
    output_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = output_path.parent / ('external-source-' + external_hash[:16] + '.xlsx')
    if not snapshot.exists():
        shutil.copy2(external_path, snapshot)
    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != external_hash:
        raise ValueError('External source snapshot hash mismatch')
    report = dict(source_result=str(result_path), source_result_sha256=source_hash,
        external_source=str(external_path), external_sha256=external_hash, snapshot=str(snapshot),
        sheet=sheet, coordinate_units='mm', tolerance_mm=tolerance,
        match_counts=audit['状态'].value_counts().to_dict(),
        side_counts=enriched['外部材料侧状态'].value_counts().to_dict(),
        limitation='External values are metadata only. Combined cells are preserved verbatim; no side/grade/thickness splitting is inferred.')
    with pd.ExcelWriter(output_path) as writer:
        enriched.loc[:, frame.columns].to_excel(writer, sheet_name='焊口表', index=False)
        frame.to_excel(writer, sheet_name='原始算法结果', index=False)
        audit.to_excel(writer, sheet_name='外部匹配核查', index=False)
        external_audit.to_excel(writer, sheet_name='外部表覆盖', index=False)
    assert hashlib.sha256(result_path.read_bytes()).hexdigest() == source_hash
    output_path.with_suffix('.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report
