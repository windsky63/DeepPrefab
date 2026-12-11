"""Input identity stays intact; numerical state and inspectable evidence are separate."""
from pathlib import Path
import json

import numpy as np
import pandas as pd

from .topology import Topology
from .policy import Policy
from .rules import CompiledRules, REGISTRY, DISABLED
from .solver import Solver


COLUMNS = ['管线号', '页码', '焊点编号', '管段编号', '公称直径', '焊点外径', '英制', '吋径', '壁厚系列1', '壁厚系列2', '材质1', '材质2', '焊点类型', '焊接类型', '管路等级', '热处理', '管道级别', '焊接材料1', '描述1', '数量1', '单位1', '材料唯一码1', '元件1坐标', '焊接材料2', '描述2', '数量2', '单位2', '材料唯一码2', '元件2坐标', '焊点位置', '焊点坐标(焊缝两侧管子坐标)', '焊口位置信息标识符', '单元号']
EVENT_COLUMNS = ['round','phase','region','index','line','weld','before','after','reason']
PLAN_COLUMNS = ['region','restored_candidate','before_inches','after_inches','before_fields','after_fields','actual_to_field','actual_to_prefab']


def inch(value):
    key = str(value).strip().replace(' ', '')
    fractions = {'1/8':.125,'1/4':.25,'3/8':.375,'1/2':.5,'3/4':.75,'11/4':1.25,'11/2':1.5,'21/2':2.5,'31/2':3.5}
    return fractions[key] if key in fractions else float(key)


def read_inputs(input_file, equipment_file=None):
    frame = pd.read_excel(input_file)
    if len(frame.columns) == 34:
        frame = frame.iloc[:, :33].copy()
    if len(frame.columns) != 33:
        raise ValueError('输入需为固定33列或含派生规则列的34列；不自动猜测其他表头映射')
    frame.columns = COLUMNS
    frame['管线号'] = frame['管线号'].astype(str).str.strip()
    frame['英制'] = frame['英制'].map(inch)
    if not np.isfinite(frame['英制']).all() or frame['英制'].le(0).any():
        raise ValueError('英制寸径缺失、非正或无效，不能计算固定口径预制率')
    for column in ['公称直径','数量1','数量2']:
        frame[column] = pd.to_numeric(frame[column], errors='coerce')
    empty_install = pd.DataFrame(columns=['设备法兰口坐标','备注'])
    empty_connections = pd.DataFrame(columns=['管线号','设备位号','设备法兰口坐标'])
    if equipment_file is None:
        return frame, (empty_install, empty_connections)
    book = pd.ExcelFile(equipment_file)
    install = pd.read_excel(book, sheet_name='安装口坐标') if '安装口坐标' in book.sheet_names else empty_install
    connections = pd.read_excel(book, sheet_name='设备连接信息') if '设备连接信息' in book.sheet_names else empty_connections
    return frame, (install, connections)


def numbered_frame(solver, ledger=None):
    from .output_labels import label_frame
    frame = solver.model.frame.copy()
    frame['焊点类型'] = np.where(solver.state, 'S', 'F')
    frame['管段编号'] = None
    frame = label_frame(frame)
    frame['规则'] = 'S-F000'
    if ledger is not None:
        first = {}
        for row in ledger:
            first.setdefault(row['index'], row['rule'])
        frame['规则'] = [first[i] for i in frame.index]
    return frame


def run(input_file, equipment_file, output, policy_file=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    frame, equipment = read_inputs(input_file, equipment_file)
    return run_frame(frame,equipment,output,policy_file)


def run_frame(frame,equipment,output,policy_file=None,source_context=None):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    policy = Policy.load(policy_file)
    model = Topology(frame,source_context,policy)
    rules = CompiledRules(model, policy, equipment)
    solver = Solver(model, rules, policy)

    def snapshot(current, round_no):
        ledger = current.reason_ledger()
        numbered_frame(current, ledger).to_excel(output / f'round-{round_no:02d}.xlsx', index=False)
        pd.DataFrame(ledger).to_csv(output / f'round-{round_no:02d}-reasons.csv', index=False, encoding='utf-8-sig')
        (output / 'iteration.json').write_text(json.dumps(dict(status=current.status, rounds=current.history),
            ensure_ascii=False, indent=2), encoding='utf-8')
        pd.DataFrame(current.events, columns=EVENT_COLUMNS).to_csv(output / 'state_changes.csv', index=False, encoding='utf-8-sig')

    solver.solve(snapshot)
    ledger = solver.reason_ledger()
    result = numbered_frame(solver, ledger)
    if source_context is None:
        result.to_excel(output / 'result-运行后.xlsx', index=False)
    else:
        from .source_dimensions import DIMENSION_COLUMNS
        dimension_frame=pd.DataFrame(model.dimension_records,columns=DIMENSION_COLUMNS)
        with pd.ExcelWriter(output / 'result-运行后.xlsx') as writer:
            result.to_excel(writer,sheet_name='焊口表',index=False)
            provenance=pd.DataFrame([dict(index=i,焊点编号=result.iloc[i]['焊点编号'],SF=result.iloc[i]['焊点类型'],
                来源=w['origin'],源焊口UCI=w.get('source_uid',''),原始编号=w.get('original_id',''),
                源记录=json.dumps(w.get('source_records',w.get('refs',[])),ensure_ascii=False),绑定状态=w['source_status'],
                源连接坐标=json.dumps(w.get('connection_points',[w['point']]),ensure_ascii=False)) for i,w in enumerate(source_context['weld_provenance'])])
            provenance.to_excel(writer,sheet_name='焊口来源',index=False)
            pd.DataFrame([dict(单元号=c['unit'],材料唯一码=c['id'],源类型=c['source_type'],业务类型=c['kind'],类型依据=c['type_basis'],
                源UCI=c['uid'],材料代码=c['code'],描述=c['description'],实体长度米=c.get('length_m'),计料=c['outputs_material'],
                源文件=c['source_file'],材料描述类型=c.get('material_kind',c['kind']),SKEY=c.get('skey',''),分类证据=json.dumps(c.get('type_evidence',{}),ensure_ascii=False),
                端口=json.dumps(c['ports'],ensure_ascii=False)) for c in source_context['components']]).to_excel(writer,sheet_name='元件与类型',index=False)
            pd.DataFrame(source_context['assembly_links']).to_excel(writer,sheet_name='源装配连接',index=False)
            dimension_frame.to_excel(writer,sheet_name='S-F014尺寸及裕量',index=False)
        dimension_frame.to_csv(output/'source_dimensions.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(ledger).to_csv(output / 'reason_ledger.csv', index=False, encoding='utf-8-sig')
    (output/'adjustment_substitutions.json').write_text(json.dumps(dict(
        pairs=rules.adjustment_substitution_audit,
        rejected=rules.adjustment_substitution_rejections,
        requirements=[dict(key=r.key, original_welds=r.ends, allowed_substitutes=r.external,
            original_fields=[i for i in r.ends if not solver.state[i]],
            substitute_fields=[i for i in r.external if not solver.state[i]])
            for r in rules.requirements if r.rule=='S-F016' and r.kind=='ordinary_run']),
        ensure_ascii=False,indent=2),encoding='utf-8')
    (output/'equipment_interface_paths.json').write_text(json.dumps(rules.interface_path_audit,
        ensure_ascii=False,indent=2),encoding='utf-8')
    pd.DataFrame(solver.planner.plan_records, columns=PLAN_COLUMNS).to_csv(output / 'cut_replacements.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame(solver.events, columns=EVENT_COLUMNS).to_csv(output / 'state_changes.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame([dict(key=r.key, rule=r.rule, phase=r.phase, kind=r.kind,
        watch=','.join(map(str,r.watch)), alternatives=json.dumps(r.choices), reason=r.reason)
        for r in rules.requirements], columns=['key','rule','phase','kind','watch','alternatives','reason']).to_csv(output / 'compiled_requirements.csv', index=False, encoding='utf-8-sig')
    (output / 'validation.json').write_text(json.dumps(solver.verification(), ensure_ascii=False, indent=2), encoding='utf-8')
    (output / 'rule_registry.json').write_text(json.dumps(dict(active=REGISTRY, disabled=DISABLED), ensure_ascii=False, indent=2), encoding='utf-8')
    summary = []
    for core in model.components(solver.state, range(model.n)):
        geometry = model.geometry(core, include_source_endpoints=policy.include_source_endpoints_in_geometry)
        summary.append(dict(welds=','.join(map(str, sorted(core))), prefab_welds=len(core),
            max_span_mm=None if geometry.spans is None else geometry.spans[-1],
            second_span_mm=None if geometry.spans is None else geometry.spans[-2],
            plane_error_mm=geometry.plane_error, folded_length_m=geometry.length))
    pd.DataFrame(summary, columns=['welds','prefab_welds','max_span_mm','second_span_mm','plane_error_mm','folded_length_m']).to_csv(output / 'prefab_components.csv', index=False, encoding='utf-8-sig')
    return solver.verification()
