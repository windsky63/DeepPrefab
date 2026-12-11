"""Material identification and direction helpers preserved from the verified cycle version."""
import re
from collections import defaultdict
import numpy as np
import pandas as pd

MATERIAL_DESCRIPTION_PATTERNS = {'pipe': '管子|钢管|直管|\\bPIPES?\\b|(?=.*\\bSMLS\\b)(?=.*\\b(?:BE|PE)\\b)(?=.*HG/T20553)', 'elbow': '弯头|\\bELB(?:OW)?\\b|\\bE(?:45|90)\\b', 'flange': '法兰|\\bFLANGE\\b|\\bFLG\\b|\\bWN\\b', 'tee': '三通|\\bTEE\\b|\\bEQ\\s*TE\\b|\\bRED\\s*TE\\b', 'branch_outlet': '管台|管接台|支管台|支管座|管箍|\\bHALF\\s*COUPLING\\b|\\bWELDOLET\\b|\\bSOCKOLET\\b|\\bHALF\\s*COUP\\b|\\bRED\\s*COUP\\b|\\bOLET\\b', 'cap': '管帽|\\bCAP\\b', 'valve': '阀|\\bVALVE\\b', 'instrument': '仪表|表|计|\\bINSTRUMENT\\b', 'eccentric_reducer': '偏心异径|ECC\\.\\s*REDUCER|ECC\\s+REDUCER|RED\\s+ECC|REDUCER\\s*\\(RE\\)|ECCENTRIC\\s+REDUCER', 'concentric_reducer': '同心异径|CONC\\.?\\s*REDUCER|CONCENTRIC\\s+REDUCER', 'reducer': '异径|大小头|\\bREDUCER\\b', 'npt_or_pvc': '\\bNPT\\b|\\bPVC\\b'}
MATERIAL_IDENTIFICATION_MODE = 'A'
MATERIAL_CODE_PREFIX_PATTERNS = {'pipe': '^P', 'flange': '^F', 'elbow': '^(?:45EL|90EL)', 'tee': '^(?:RT|T)', 'branch_outlet': '^(?:HC|O)', 'cap': '^CAP', 'valve': '^V', 'eccentric_reducer': '^RE', 'concentric_reducer': '^RC', 'reducer': '^(?:RE|RC)'}
DIRECTION_MIN_SEGMENT_LENGTH = 50.0
DIRECTION_MAX_ANGLE_DEG = 3.0

def description_matches(value, pattern):
    """判断一个材料描述是否命中统一配置的正则表达式。"""
    if pd.isna(value):
        return False
    return bool(re.search(pattern, str(value), re.IGNORECASE))

def description_series_matches(series, pattern):
    """矢量化判断材料描述列是否命中统一配置的正则表达式。"""
    return series.astype('string').str.contains(pattern, na=False, case=False, regex=True)

def material_code_matches(value, component_type):
    """判断材料唯一码是否命中指定元件类型的代码前缀。"""
    pattern = MATERIAL_CODE_PREFIX_PATTERNS.get(component_type)
    if pattern is None or pd.isna(value):
        return False
    return bool(re.search(pattern, str(value).strip(), re.IGNORECASE))

def material_code_series_matches(series, component_type):
    """矢量化判断材料唯一码列的元件类型。"""
    pattern = MATERIAL_CODE_PREFIX_PATTERNS.get(component_type)
    if pattern is None:
        return pd.Series(False, index=series.index, dtype=bool)
    return series.astype('string').str.strip().str.contains(pattern, na=False, case=False, regex=True)

def material_matches(description, material_code, component_type):
    """按当前A/B/C模式判断单个元件的材料类型。"""
    mode = str(MATERIAL_IDENTIFICATION_MODE).strip().upper()
    if mode not in {'A', 'B', 'C'}:
        raise ValueError(f'无效的材料类型识别模式: {MATERIAL_IDENTIFICATION_MODE}')
    desc_pattern = MATERIAL_DESCRIPTION_PATTERNS.get(component_type)
    desc_matched = bool(desc_pattern) and description_matches(description, desc_pattern)
    code_matched = material_code_matches(material_code, component_type)
    if mode == 'A':
        return desc_matched
    if mode == 'B':
        return code_matched
    return desc_matched or code_matched

def material_series_matches(description_series, code_series, component_type):
    """按当前A/B/C模式矢量化判断元件类型。"""
    mode = str(MATERIAL_IDENTIFICATION_MODE).strip().upper()
    if mode not in {'A', 'B', 'C'}:
        raise ValueError(f'无效的材料类型识别模式: {MATERIAL_IDENTIFICATION_MODE}')
    desc_pattern = MATERIAL_DESCRIPTION_PATTERNS.get(component_type)
    desc_mask = description_series_matches(description_series, desc_pattern) if desc_pattern else pd.Series(False, index=description_series.index, dtype=bool)
    code_mask = material_code_series_matches(code_series, component_type)
    if mode == 'A':
        return desc_mask
    if mode == 'B':
        return code_mask
    return desc_mask | code_mask

def row_material_matches(row, side, component_type):
    """按行及侧别（1/2）判断元件类型。"""
    return material_matches(row.get(f'描述{side}'), row.get(f'材料唯一码{side}'), component_type)

def dataframe_side_material_matches(df_context, side, component_type):
    """按DataFrame及侧别（1/2）矢量化判断元件类型。"""
    return material_series_matches(df_context[f'描述{side}'], df_context[f'材料唯一码{side}'], component_type)

def classify_component(description, material_code):
    """按当前识别模式将元件归一为拓扑判向所需的类型。"""
    component_types = ('elbow', 'tee', 'branch_outlet', 'cap', 'pipe', 'flange', 'eccentric_reducer', 'concentric_reducer', 'reducer', 'valve', 'instrument')
    for component_type in component_types:
        if material_matches(description, material_code, component_type):
            if component_type in {'eccentric_reducer', 'concentric_reducer'}:
                return 'reducer'
            return component_type
    return 'other'


def material_description_head(description):
    """The material noun precedes specifications and installation remarks.

    Keep the sequential regex vocabulary, but do not let a later PIPE 75mm,
    FLANGE TAPS or a removable-spool installation note replace the noun.
    """
    if pd.isna(description):return ''
    return re.split(r'[;；$\r\n,，]',str(description).strip(),maxsplit=1)[0].strip()


def classify_description(description):
    """Description-only classification with reducer subtypes preserved.

    The shared patterns are inherited from the sequential algorithm. Its
    direction helper intentionally flattens reducers; material typing must not.
    """
    head=material_description_head(description)
    # Explicit full couplings are not branch outlets, despite the old broad 管箍 regex.
    if description_matches(head,r'双头管箍|\bFULL\s+COUP(?:LING)?\b'):
        return 'coupling'
    if description_matches(head,r'孔板|\bORIFICE\s+PLATE\b'):
        return 'instrument'
    order=('eccentric_reducer','concentric_reducer','elbow','tee','branch_outlet',
           'cap','pipe','flange','reducer','valve','instrument')
    for kind in order:
        if description_matches(head,MATERIAL_DESCRIPTION_PATTERNS[kind]):return kind
    # The sequential pipe regex also supports descriptions starting SMLS;BE;HG/T20553.
    if (description_matches(head,r'\bSMLS\b')
            and description_matches(description,MATERIAL_DESCRIPTION_PATTERNS['pipe'])):
        return 'pipe'
    return 'other'

def determine_direction(df_pipeline):
    """
    按“共享材料唯一码 + 元件拓扑”确定焊口走向。

    - 同一根直管的两端焊口共享材料唯一码，以两端焊口坐标向量作为高置信度方向；
    - 弯头、三通、支管台和管帽属于变向/分支/终止元件，绝不使用其端口连线判向；
    - 异径管、法兰、阀门和仪表等双端直通元件可作为无直管时的低一级方向来源；
    - 保留XY平面内整体45°安装管线的xy_pos和xy_neg方向；
    - 无可靠拓扑方向来源时保持空值，不再按焊点编号相邻关系强行推测。
    """
    if df_pipeline.empty:
        return pd.Series(dtype=object)

    def classify_direction(point1, point2):
        """按与标准轴向的夹角分类，方向不区分正反。"""
        vector = np.asarray(point2, dtype=float) - np.asarray(point1, dtype=float)
        if not np.isfinite(vector).all():
            return None
        length = float(np.linalg.norm(vector))
        if length <= DIRECTION_MIN_SEGMENT_LENGTH:
            return None
        unit_vector = vector / length
        sqrt_half = np.sqrt(0.5)
        standard_directions = {'x': np.array([1.0, 0.0, 0.0]), 'y': np.array([0.0, 1.0, 0.0]), 'z': np.array([0.0, 0.0, 1.0]), 'xy_pos': np.array([sqrt_half, sqrt_half, 0.0]), 'xy_neg': np.array([sqrt_half, -sqrt_half, 0.0])}
        best_direction = None
        best_angle = float('inf')
        for direction_name, standard_vector in standard_directions.items():
            cosine = float(np.clip(abs(np.dot(unit_vector, standard_vector)), 0.0, 1.0))
            angle = float(np.degrees(np.arccos(cosine)))
            if angle < best_angle:
                best_direction = direction_name
                best_angle = angle
        if best_angle <= DIRECTION_MAX_ANGLE_DEG:
            return best_direction
        return None

    def normalize_component_code(value):
        if pd.isna(value):
            return None
        code = str(value).strip()
        if not code or code.lower() == 'nan':
            return None
        return code
    component_occurrences = defaultdict(list)
    for row_index, row in df_pipeline.iterrows():
        unit_no = row.get('单元号')
        unit_key = '' if pd.isna(unit_no) else str(unit_no).strip()
        for side in (1, 2):
            component_code = normalize_component_code(row.get(f'材料唯一码{side}'))
            if component_code is None:
                continue
            component_occurrences[unit_key, component_code].append({'index': row_index, 'description': row.get(f'描述{side}'), 'material_code': component_code})
    direction_state = {}
    ambiguous_indices = set()

    def assign_direction(row_index, direction, confidence, source_key):
        if direction is None or row_index in ambiguous_indices:
            return
        current = direction_state.get(row_index)
        if current is None or confidence > current[1]:
            direction_state[row_index] = (direction, confidence, source_key)
        elif confidence == current[1] and direction != current[0]:
            direction_state.pop(row_index, None)
            ambiguous_indices.add(row_index)
    inline_component_confidence = {'pipe': 300, 'reducer': 220, 'flange': 200, 'valve': 180, 'instrument': 180}
    direction_changing_components = {'elbow', 'tee', 'branch_outlet', 'cap'}
    for component_key, occurrences in component_occurrences.items():
        unique_occurrences = {}
        component_values = []
        for occurrence in occurrences:
            unique_occurrences.setdefault(occurrence['index'], occurrence)
            component_values.append((occurrence['description'], occurrence['material_code']))
        component_types = [classify_component(description, material_code) for description, material_code in component_values]
        component_type = next((item for item in component_types if item != 'other'), 'other')
        if component_type in direction_changing_components:
            continue
        if component_type not in inline_component_confidence:
            continue
        row_indices = list(unique_occurrences)
        if len(row_indices) > 2 and component_type == 'pipe':
            farthest_pair = None
            farthest_distance = -1.0
            for first_pos in range(len(row_indices) - 1):
                for second_pos in range(first_pos + 1, len(row_indices)):
                    first_index = row_indices[first_pos]
                    second_index = row_indices[second_pos]
                    first_point = df_pipeline.loc[first_index, ['x', 'y', 'z']].to_numpy(dtype=float)
                    second_point = df_pipeline.loc[second_index, ['x', 'y', 'z']].to_numpy(dtype=float)
                    if not np.isfinite(first_point).all() or not np.isfinite(second_point).all():
                        continue
                    distance = float(np.linalg.norm(second_point - first_point))
                    if distance > farthest_distance:
                        farthest_distance = distance
                        farthest_pair = (first_index, second_index, first_point, second_point)
            if farthest_pair is not None:
                first_index, second_index, first_point, second_point = farthest_pair
                direction = classify_direction(first_point, second_point)
                for row_index in (first_index, second_index):
                    assign_direction(row_index, direction, 260, component_key)
            continue
        if len(row_indices) != 2:
            continue
        point1 = df_pipeline.loc[row_indices[0], ['x', 'y', 'z']].to_numpy(dtype=float)
        point2 = df_pipeline.loc[row_indices[1], ['x', 'y', 'z']].to_numpy(dtype=float)
        direction = classify_direction(point1, point2)
        confidence = inline_component_confidence[component_type]
        for row_index in row_indices:
            assign_direction(row_index, direction, confidence, component_key)
    directions = pd.Series(index=df_pipeline.index, dtype=object)
    for row_index, (direction, _, _) in direction_state.items():
        directions.loc[row_index] = direction
    return directions
