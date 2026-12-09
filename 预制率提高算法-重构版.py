"""Standalone refactored algorithm entry; no legacy-script execution."""
from pathlib import Path
import sys

new_column_names = ['管线号', '页码', '焊点编号', '管段编号', '公称直径', '焊点外径', '英制', '吋径', '壁厚系列1', '壁厚系列2', '材质1', '材质2', '焊点类型', '焊接类型', '管路等级', '热处理', '管道级别', '焊接材料1', '描述1', '数量1', '单位1', '材料唯一码1', '元件1坐标', '焊接材料2', '描述2', '数量2', '单位2', '材料唯一码2', '元件2坐标', '焊点位置', '焊点坐标(焊缝两侧管子坐标)', '焊口位置信息标识符', '单元号']


def run_legacy_table(input_file, equipment_file, output, policy_file=None):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from prefab_engine.io import run as execute
    return execute(input_file, equipment_file, output, policy_file or Path(__file__).with_name('policy.json'))


def run(input_file, output, policy_file=None, jobs=4, line_attribute='ATTRIBUTE136', stock_cs_m=12., stock_ss_m=6.):
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from prefab_engine.source_run import run_source
    return run_source(input_file,output,policy_file or Path(__file__).with_name('policy.json'),jobs,line_attribute,stock_cs_m,stock_ss_m)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--policy', type=Path, help='项目策略JSON；可设置共面开关及毫米偏差量')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--line-attribute',default='ATTRIBUTE136',help='PCF物理管线号字段；缺失时用PIPELINE-REFERENCE')
    parser.add_argument('--stock-cs-m',type=float,default=12.,help='普通碳钢长管分料长度；派生焊口单独记录')
    parser.add_argument('--stock-ss-m',type=float,default=6.,help='明确不锈钢长管分料长度')
    args = parser.parse_args()
    run(args.input,args.output,args.policy,args.jobs,args.line_attribute,args.stock_cs_m,args.stock_ss_m)
