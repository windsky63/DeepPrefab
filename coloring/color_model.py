"""Color 213.nwc through the installed Navisworks COM API, save a separate NWD."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import shutil
import pandas as pd
if __package__:
    from .color_correspondence import prefab_spool
else:
    from color_correspondence import prefab_spool

REVIEW_COLORS={'S':(.10,.90,.20),'F':(1.,.08,.08),'INSTALL':(1.,.08,.08),
               'ODD':(.10,.90,.20),'EVEN':(.10,.40,1.),
               'UNMATCHED':(.85,.85,.85),'AMBIGUOUS':(.85,.85,.85)}

VIEW_SCHEME='legacy_spool_parity'
VIEW_LEGEND={'green':'奇数预制段元件及S焊口','blue':'偶数预制段元件',
             'red':'F焊口及安装元件','gray':'其他（未匹配、冲突或编号无法确认）'}

def spool_color(group):
    """Legacy letter-sum parity; current R<number> names use their serial number."""
    name=group.rsplit('/',1)[-1].upper()
    match=re.fullmatch(r'R(\d+)',name)
    if match: number=int(match.group(1))
    elif re.fullmatch(r'[A-Z]+',name): number=sum(ord(c)-ord('A')+1 for c in name)
    else: return REVIEW_COLORS['UNMATCHED']
    return REVIEW_COLORS['ODD' if number%2 else 'EVEN']

def weld_spool_map(rows):
    candidates=defaultdict(set)
    for row in rows:
        group=prefab_spool(row);p=coord(row['焊点位置'])
        if group and p is not None:candidates[normalize(row['管线号'])+'\t'+','.join(map(str,p))].add(group)
    return {key:next(iter(values)) for key,values in candidates.items() if len(values)==1}

def normalize(v):
    return '' if pd.isna(v) else str(v).replace(' ','').strip()

def coord(v):
    try:
        vals=str(v).strip('()').split(',')
        if len(vals)!=3: return None
        return tuple(round(float(x)) for x in vals)
    except (ValueError,TypeError): return None

def color(table, model, output, native=True):
    import pythoncom
    import win32com.client as com
    data=pd.read_excel(table)
    required=['单元号','管线号','焊点编号','焊点位置','焊点类型','管段编号','材料唯一码1','材料唯一码2']
    data[required]  # fail before touching Navisworks if the table is incomplete
    coords=defaultdict(set); materials=defaultdict(set); weldids=defaultdict(set)
    for _,row in data.iterrows():
        line=normalize(row['管线号']); state=row['焊点类型']
        key=coord(row['焊点位置'])
        if key is not None: coords[(line,key)].add(state)
        weldids[(line,normalize(row['焊点编号']))].add(state)
        segment=normalize(row['管段编号'])
        group=prefab_spool(row) or 'INSTALL'
        for side in (1,2):
            code=normalize(row[f'材料唯一码{side}'])
            if code and code!='-': materials[(line,code)].add(group)
    colors=dict(REVIEW_COLORS)
    for groups in materials.values():
        for group in groups:
            if group not in colors: colors[group]=spool_color(group)
    if native:
        output.mkdir(parents=True,exist_ok=True)
        source_input=table.with_name('source-input.json.gz')
        if not source_input.is_file():
            raise FileNotFoundError('PCF/IDF source context is required to map source material identities to model components')
        snapshot=output/'coloring-code';snapshot.mkdir(exist_ok=True)
        coloring_names=('ColorPlugin.cs','run_color.ps1','color_model.py','color_correspondence.py')
        for name in coloring_names:
            shutil.copy2(Path(__file__).with_name(name),snapshot/name)
        code_hashes={name:hashlib.sha256((snapshot/name).read_bytes()).hexdigest() for name in coloring_names}
        (snapshot/'code_hashes.json').write_text(json.dumps(code_hashes,indent=2),encoding='utf-8')
        weld_map={line+'\t'+','.join(map(str,key)):next(iter(v)) if len(v)==1 else 'AMBIGUOUS'
                  for (line,key),v in coords.items()}
        id_map={line+'\t'+key:next(iter(v)) if len(v)==1 else 'AMBIGUOUS' for (line,key),v in weldids.items()}
        material_map={}
        for (line,key),v in materials.items():
            segments=v-{'INSTALL'}
            material_map[line+'\t'+key]=next(iter(segments)) if len(segments)==1 else ('AMBIGUOUS' if segments else 'INSTALL')
        plan=dict(welds=weld_map,ids=id_map,materials=material_map,weld_spools=weld_spool_map(data.to_dict('records')),
                  options=dict(source_input=str(source_input.resolve()),table=str(table.resolve()),python=sys.executable,
                      site_marker_scale='1',build_spool_sets='true',view_scheme=VIEW_SCHEME,
                      correspondence_script=str(Path(__file__).with_name('color_correspondence.py').resolve())),
                  colors={k:','.join(map(str,v)) for k,v in colors.items()})
        planfile=output/'color_plan.json';planfile.write_text(json.dumps(plan,ensure_ascii=False),encoding='utf-8')
        install=Path('D:/Autodesk 2019/Navisworks Manage 2019')
        subprocess.run(['powershell','-NoProfile','-ExecutionPolicy','Bypass','-File',str(Path(__file__).with_name('run_color.ps1')),
            '-Install',str(install),'-Plan',str(planfile.resolve()),'-OutputDir',str(output.resolve()),'-Model',str(model.resolve())],check=True)
        report=json.loads((output/'native_report.json').read_text(encoding='utf-8-sig'))
        correspondence=json.loads((output/'material_correspondence_report.json').read_text(encoding='utf-8'))
        view_report=json.loads((output/'view_report.json').read_text(encoding='utf-8-sig'))
        matched=pd.read_csv(output/'model_matches.tsv',sep='\t')
        matched.to_csv(output/'model_matches.csv',index=False,encoding='utf-8-sig')
        matched_keys=set(matched.loc[(matched['kind']=='weld') & matched['group'].isin(['S','F'])].apply(
            lambda r:str(r['line'])+'\t'+str(r['identifier']),axis=1))
        missing=sorted(set(weld_map)-matched_keys)
        (output/'unmatched_table_weld_keys.json').write_text(json.dumps(missing,ensure_ascii=False,indent=2),encoding='utf-8')
        report.update(counts={str(k):int(v) for k,v in matched.groupby(['kind','group']).size().to_dict().items()},
                      backend='Navisworks in-process .NET plugin',
                      table_weld_key_count=len(weld_map),matched_table_weld_keys=len(set(weld_map)&matched_keys),
                      unmatched_table_weld_keys=len(missing),
                      material_correspondence=correspondence,
                      view_scheme=view_report,
                      legend=VIEW_LEGEND,
                      table_sha256=hashlib.sha256(table.read_bytes()).hexdigest(),model_sha256=hashlib.sha256(model.read_bytes()).hexdigest())
        (output/'color_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        target=output/'213-colored.nwd'
        if not target.exists() or not target.stat().st_size:raise RuntimeError('Review model not saved')
        for name,expected in code_hashes.items():
            if hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()!=expected:
                raise RuntimeError('Coloring code changed during generation: '+name)
        print('Saved',target,flush=True)
        return report
    selections={}; matches=[]; property_errors=[]
    pipeline_names=set(data['管线号'].map(normalize))
    app=com.Dispatch('Navisworks.Document.16')
    app.OpenFile(str(model.resolve()))
    s=com.gencache.EnsureDispatch(app.State)
    def obj(kind):
        return com.Dispatch(s.ObjectFactory(kind).QueryInterface(pythoncom.IID_IDispatch))
    s.OverrideResetAll()
    def add(node,group):
        if group not in selections: selections[group]=obj(18)
        selections[group].Paths().Add(s.GetFirstInstanceOfNode(node))
    stack=[(s.CurrentPartition,'')]; visited=0; inspected=0
    while stack:
        node,line=stack.pop(); visited+=1
        props={}
        # Geometry children inherit their parent component color; do not recolor them.
        if not hasattr(node,'Children'): continue
        inspected+=1
        for attr in node.Attributes():
            try:
                for p in attr.Properties():
                    key=p.UserName
                    if key in ('管 线 号','管线号','焊点坐标','焊点编号','元件编号'):
                        props[key]=p.value
            except Exception as exc:
                property_errors.append({'node':node.UserName,'error':str(exc)})
        if '管 线 号' in props: line=normalize(props['管 线 号'])
        if '管线号' in props: line=normalize(props['管线号'])
        # Pipeline groups have names equal to the table pipeline number.
        if normalize(node.UserName) in pipeline_names: line=normalize(node.UserName)
        group=None;kind=None;identifier=None
        if '焊点坐标' in props:
            kind='weld';identifier=str(props['焊点坐标'])
            states=coords.get((line,coord(props['焊点坐标'])),set())
            # Cross-check identifier when available; never silently resolve conflicts.
            byid=weldids.get((line,normalize(props.get('焊点编号',''))),set())
            states=states | byid if states and byid else states
            group=next(iter(states)) if len(states)==1 else ('AMBIGUOUS' if states else 'UNMATCHED')
        elif '元件编号' in props:
            kind='component';identifier=normalize(props['元件编号'])
            groups=materials.get((line,identifier),set())-{'INSTALL'}
            if len(groups)==1: group=next(iter(groups))
            elif len(groups)>1: group='AMBIGUOUS'
            else: group='INSTALL' if (line,identifier) in materials else 'UNMATCHED'
        if group:
            add(node,group)
            matches.append(dict(kind=kind,line=line,identifier=identifier,group=group,node=node.UserName))
        # Children still need inspection because welds and component groups coexist.
        stack.extend((child,line) for child in node.Children())
        if inspected%1000==0: print('Inspected',inspected,'objects; visited',visited,'nodes',flush=True)
    for group,selection in selections.items():
        rgb=colors[group] if group in colors else spool_color(group)
        v=obj(3);v.SetValue(*rgb);s.OverrideColor(selection,v)
    output.mkdir(parents=True,exist_ok=True)
    pd.DataFrame(matches).to_csv(output/'model_matches.csv',index=False,encoding='utf-8-sig')
    counts=pd.DataFrame(matches).groupby(['kind','group']).size().to_dict()
    report={'visited':visited,'matched_weld_nodes':sum(r['kind']=='weld' and r['group'] in ('S','F') for r in matches),
        'counts':{str(k):int(v) for k,v in counts.items()},'property_errors':property_errors,
        'table_sha256':hashlib.sha256(table.read_bytes()).hexdigest(),
        'model_sha256':hashlib.sha256(model.read_bytes()).hexdigest(),
        'legend':VIEW_LEGEND}
    (output/'color_report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    if not report['matched_weld_nodes']: raise RuntimeError('No weld nodes matched; no review model saved')
    target=output/'213-colored.nwd'
    app.SaveFile(str(target.resolve()))
    if not target.exists() or not target.stat().st_size: raise RuntimeError('Navisworks did not save the review model')
    print('Saved',target,flush=True)
    return report

def default_model():
    here=Path(__file__).resolve().parents[1]/'model'
    config=here/'model_source.json'
    if not config.exists(): raise RuntimeError('Reviewed deduplicated model configuration is missing')
    source=json.loads(config.read_text(encoding='utf-8'))
    model=(here/source['model_path']).resolve()
    if hashlib.sha256(model.read_bytes()).hexdigest()!=source['sha256']:
        raise RuntimeError('Reviewed base model changed; verify it before coloring')
    return model

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--table',type=Path,required=True)
    p.add_argument('--model',type=Path)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    color(a.table,a.model if a.model is not None else default_model(),a.output)
