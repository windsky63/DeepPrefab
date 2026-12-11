"""Display labels only; never change construction connectivity or S/F."""
from collections import defaultdict


def letter_label(number):
    label = ''
    while number:
        number, remainder = divmod(number - 1, 26)
        label = chr(65 + remainder) + label
    return label


def label_frame(frame):
    """Number S-connected materials within each unit/line in input order."""
    result = frame.copy()
    result['管段编号'] = None
    for _, group in result[result['焊点类型'].eq('S')].groupby(['单元号', '管线号'], sort=False, dropna=False):
        by_code = defaultdict(set)
        for i, row in group.iterrows():
            for col in ('材料唯一码1', '材料唯一码2'):
                code = row[col]
                if code is not None and str(code).strip() not in ('', '-', 'nan'):
                    by_code[str(code).strip()].add(i)
        remaining = set(group.index)
        serial = 0
        for start in group.index:
            if start not in remaining:
                continue
            serial += 1
            pending = [start]
            remaining.remove(start)
            while pending:
                i = pending.pop()
                result.at[i, '管段编号'] = letter_label(serial)
                for col in ('材料唯一码1', '材料唯一码2'):
                    adjacent = by_code.get(str(result.at[i, col]).strip(), set()) & remaining
                    remaining.difference_update(adjacent)
                    pending.extend(sorted(adjacent))
    return result
