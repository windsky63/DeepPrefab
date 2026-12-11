"""Primary PCF/IDF execution, isolated unit solves and weld workbook output."""
from concurrent.futures import ProcessPoolExecutor,as_completed
import contextlib
from datetime import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil

import pandas as pd

from .source_input import load_sources
from .io import COLUMNS,run_frame


def dump(path,data):
    if str(path).endswith('.gz'):
        with gzip.open(path,'wt',encoding='utf-8') as f:json.dump(data,f,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    else:Path(path).write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')


def solve_unit(task):
    input_file,folder,policy=task;folder=Path(folder)
    with gzip.open(input_file,'rt',encoding='utf-8') as f:data=json.load(f)
    folder.mkdir(parents=True,exist_ok=True)
    equipment=pd.DataFrame(data['equipment'],columns=['管线号','设备位号','设备法兰口坐标'])
    with (folder/'algorithm.log').open('w',encoding='utf-8') as log,contextlib.redirect_stdout(log),contextlib.redirect_stderr(log):
        result=run_frame(pd.DataFrame(data['rows'],columns=COLUMNS),(equipment[['设备法兰口坐标']],equipment),folder,policy,data)
    dump(folder/'global_indices.json',data['global_indices'])
    return dict(unit=data['unit'],rows=len(data['rows']),status=result['status'],
        implemented_constraints_passed=result['implemented_constraints_passed'],unresolved=len(result['unresolved']),
        warnings=len(result['input_quality_warnings']))


def run_source(input_path,output,policy_file,jobs=4,line_attribute='ATTRIBUTE136',stock_cs_m=12.,stock_ss_m=6.,external_table=None,external_sheet=0):
    output=Path(output).resolve()
    if output.exists() and any(output.iterdir()):raise ValueError('Output must be a new or empty directory; existing results are preserved')
    output.mkdir(parents=True,exist_ok=True)
    code=Path(__file__).resolve().parents[1];snapshot=output/'code';snapshot.mkdir()
    for folder in ('prefab_engine','source_parsers'):
        shutil.copytree(code/folder,snapshot/folder,ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(code/'预制率提高算法-重构版.py',snapshot/'algorithm.py')
    shutil.copyfile(policy_file,snapshot/'policy.json')
    shutil.copytree(code/'docs',snapshot/'docs')
    dump(output/'source_options.json',dict(input=str(Path(input_path).resolve()),jobs=jobs,line_attribute=line_attribute,
        stock_cs_m=stock_cs_m,stock_ss_m=stock_ss_m,source_shop_field_labels='reference_only'))
    initial_hashes={str(p.relative_to(snapshot)):hashlib.sha256(p.read_bytes()).hexdigest() for p in snapshot.rglob('*') if p.is_file()}
    dump(output/'code_hashes.json',initial_hashes)
    data=load_sources(input_path,jobs,line_attribute,stock_cs_m,stock_ss_m)
    dump(output/'source-input.json.gz',data);dump(output/'source_manifest.json',data['manifest']);dump(output/'source_summary.json',data['summary'])
    type_audit=pd.DataFrame([dict(unit=c['unit'],material=c['id'],source_file=c['source_file'],
        source_line=c['source_line'],source_type=c['source_type'],skey=c.get('skey',''),description=c['description'],
        **c.get('type_evidence',{})) for c in data['components']])
    type_audit.to_csv(output/'material_type_audit.csv',index=False,encoding='utf-8-sig')
    dump(output/'parser_connection_facts.json',data.get('parser_connection_facts',[]))
    print('SOURCE normalized:',json.dumps(data['summary'],ensure_ascii=False),flush=True)
    by_unit={}
    for i,row in enumerate(data['rows']):by_unit.setdefault(row['单元号'],[]).append(i)
    tasks=[]
    for n,(unit,indices) in enumerate(sorted(by_unit.items())):
        index_map={i:j for j,i in enumerate(indices)}
        lines={data['rows'][i]['管线号'] for i in indices}
        own=dict(schema=data['schema'],unit=unit,global_indices=indices,rows=[data['rows'][i] for i in indices],
            components=[c for c in data['components'] if c['unit']==unit],
            weld_provenance=[dict(data['weld_provenance'][i],index=index_map[i]) for i in indices],
            assembly_links=[dict(link,weld_a=index_map[link['weld_a']],weld_b=index_map[link['weld_b']]) for link in data['assembly_links'] if link['weld_a'] in index_map and link['weld_b'] in index_map],
            valve_flange_requirements=[dict(fact,weld_index=index_map[fact['weld_index']]) for fact in data.get('valve_flange_requirements',[]) if fact['weld_index'] in index_map],
            equipment_first_weld_requirements=[dict(fact,weld_index=index_map[fact['weld_index']]) for fact in data.get('equipment_first_weld_requirements',[]) if fact['weld_index'] in index_map],
            equipment=[e for e in data['equipment'] if e['管线号'] in lines and e.get('source_unit',unit)==unit],
            warnings=[w for w in data['warnings'] if w.get('unit')==unit or w.get('index') in index_map])
        folder=output/'units'/f'{n:03d}-{unit}';folder.parent.mkdir(exist_ok=True)
        source=folder.parent/f'{n:03d}-input.json.gz';dump(source,own)
        tasks.append((str(source),str(folder),str(snapshot/'policy.json')))
    results=[]
    if jobs>1 and len(tasks)>1:
        with ProcessPoolExecutor(max_workers=min(jobs,len(tasks))) as pool:
            for future in as_completed([pool.submit(solve_unit,task) for task in tasks]):
                value=future.result();results.append(value);print('SOURCE unit:',json.dumps(value,ensure_ascii=False),flush=True)
    else:
        for task in tasks:
            value=solve_unit(task);results.append(value);print('SOURCE unit:',json.dumps(value,ensure_ascii=False),flush=True)
    dimension_frames=[pd.read_csv(Path(folder)/'source_dimensions.csv') for _,folder,_ in tasks
                      if (Path(folder)/'source_dimensions.csv').is_file()]
    dimensions=pd.concat(dimension_frames,ignore_index=True) if dimension_frames else pd.DataFrame()
    dimensions.to_csv(output/'source_dimensions.csv',index=False,encoding='utf-8-sig')
    interface_paths=[]
    for _,folder,_ in tasks:
        audit=Path(folder)/'equipment_interface_paths.json'
        if audit.is_file():
            interface_paths.extend(dict(record,index_scope='unit_local') for record in json.loads(audit.read_text(encoding='utf-8')))
    dump(output/'equipment_interface_paths.json',interface_paths)
    final=pd.DataFrame(data['rows'],columns=COLUMNS);final['规则']=''
    for _,folder,_ in tasks:
        folder=Path(folder);result=pd.read_excel(folder/'result-运行后.xlsx')
        indices=json.loads((folder/'global_indices.json').read_text(encoding='utf-8'))
        for column in ('焊点类型','规则'):final.loc[indices,column]=result[column].to_numpy()
        final.loc[indices,'管段编号']=result['管段编号'].to_numpy()
    with pd.ExcelWriter(output/'result-运行后.xlsx') as writer:
        final.to_excel(writer,sheet_name='焊口表',index=False)
        pd.DataFrame([dict(index=i,单元号=final.iloc[i]['单元号'],管线号=final.iloc[i]['管线号'],焊点编号=final.iloc[i]['焊点编号'],SF=final.iloc[i]['焊点类型'],
            来源=w['origin'],源焊口UCI=w.get('source_uid',''),原始编号=w.get('original_id',''),绑定状态=w['source_status'],
            源连接坐标=json.dumps(w.get('connection_points',[w['point']]),ensure_ascii=False),
            源记录=json.dumps(w.get('source_records',w.get('refs',[])),ensure_ascii=False)) for i,w in enumerate(data['weld_provenance'])]).to_excel(writer,sheet_name='焊口来源',index=False)
        pd.DataFrame([dict(单元号=c['unit'],材料唯一码=c['id'],源UCI=c['uid'],原始类型=c['source_type'],业务类型=c['kind'],类型依据=c['type_basis'],
            材料代码=c['code'],描述=c['description'],材料描述类型=c.get('material_kind',c['kind']),实体长度米=c['length_m'],计料=c['outputs_material'],源文件=c['source_file']) for c in data['components']]).to_excel(writer,sheet_name='元件类型及长度',index=False)
        type_audit.to_excel(writer,sheet_name='描述及SKEY类型核查',index=False)
        pd.DataFrame(data['assembly_links']).to_excel(writer,sheet_name='装配连接',index=False)
        pd.DataFrame([dict(单元号=v['unit'],阀门唯一码=v['valve'][1],SKEY=v['skey'],描述=v['description'],
            方向状态=v['direction_status'],方向依据=json.dumps(v['direction_basis'],ensure_ascii=False),
            阀杆原始及解析=json.dumps(v.get('spindle_observations',[]),ensure_ascii=False),
            两侧接口=json.dumps(v['ports'],ensure_ascii=False),源文件=v['source_file'],源行=v['source_line'])
            for v in data.get('valve_direction_audit',[])]).to_excel(writer,sheet_name='阀门方向及法兰核查',index=False)
        pd.DataFrame(data.get('valve_flange_requirements',[])).to_excel(writer,sheet_name='方向阀法兰现场口',index=False)
        pd.DataFrame([{**r,'materials':json.dumps(r['materials'],ensure_ascii=False),
            'interface_point':json.dumps(r['interface_point']),
            'weld_point':json.dumps(r.get('weld_point'))} for r in data.get('equipment_first_weld_audit',[])]).to_excel(writer,sheet_name='设备首道焊口追踪',index=False)
        pd.DataFrame(data['warnings']).to_excel(writer,sheet_name='输入待核对',index=False)
        dimensions.to_excel(writer,sheet_name='S-F014尺寸及裕量',index=False)
        pd.DataFrame([{k:json.dumps(v,ensure_ascii=False) if isinstance(v,(list,dict)) else v
                       for k,v in r.items()} for r in interface_paths]).to_excel(writer,sheet_name='S-F031设备接口路径',index=False)
    total=float(final['英制'].sum());prefab=float(final.loc[final['焊点类型'].eq('S'),'英制'].sum())
    report=dict(architecture='PCF/IDF primary input',input=str(Path(input_path).resolve()),source_summary=data['summary'],
        rows=len(final),total_inches=total,prefab_inches=prefab,rate=prefab/total if total else None,
        equipment_interface_paths=dict(status_counts={status:sum(r['status']==status for r in interface_paths)
            for status in sorted({r['status'] for r in interface_paths})}),
        implemented_constraints_passed=all(r['implemented_constraints_passed'] for r in results),units=results,
        source_length_dimensions=dict(materials=len(dimensions),
            basis_counts={str(k):int(v) for k,v in dimensions['basis'].value_counts().items()} if len(dimensions) else {},
            status_counts={str(k):int(v) for k,v in dimensions['status'].value_counts().items()} if len(dimensions) else {}),
        human_review='pending',algorithm_accepted=False,source_weld_coverage_complete=sum(w['origin']=='source' for w in data['weld_provenance'])==data['summary']['unique_source_welds'],
        source_labels_are_not_fixed_constraints=True,auto_open_model=False)
    dump(output/'report.json',report)
    if external_table is not None:
        from .external_weld_table import enrich_workbook
        from .policy import Policy
        enrich_workbook(output/'result-运行后.xlsx', external_table, output/'result-外部补充.xlsx',
                        external_sheet, Policy.load(policy_file).external_table_coordinate_tolerance_mm)
    for row in data['manifest']:
        base=Path(input_path).resolve();base=base.parent if base.is_file() else base
        if hashlib.sha256((base/row['file']).read_bytes()).hexdigest()!=row['sha256']:raise ValueError('Input source changed during calculation: '+row['file'])
    for relative,expected in initial_hashes.items():
        if relative=='algorithm.py':target=code/'预制率提高算法-重构版.py'
        elif relative=='policy.json':target=Path(policy_file)
        else:target=code/relative
        if hashlib.sha256(target.read_bytes()).hexdigest()!=expected:raise ValueError('Code changed during source calculation: '+relative)
    print('SOURCE report:',output/'report.json',flush=True)
    return report
