"""Shared connection metadata. Coordinates are millimetres, not viewer units.

Integrated from the four user-supplied scripts in 1/. No filesystem traversal,
Excel I/O or S/F decisions belong in a parser.
"""
import re


def reference_identity(reference):
    raw=str(reference or '').strip()
    text=raw.removeprefix('Copy-of-').lstrip('/\\')
    label,_,spec=text.partition('$')
    device,sep,nozzle=label.partition('/')
    # A bare E-403 is already a device tag: do not remove its final number.
    return dict(reference=raw,device_id=device.strip(),nozzle_id=nozzle.strip() if sep else '',specification=spec.strip())


def connection_summary(equipment,pipelines,installation,warnings=(),pipeline_names=()):
    names=set(pipeline_names)|{r['pipeline'] for r in equipment+pipelines}
    types=[]
    for name in sorted(names):
        e=any(r['pipeline']==name for r in equipment)
        p=any(r['pipeline']==name or r['connected_pipeline']==name for r in pipelines)
        types.append(dict(pipeline=name,type='B' if e and p else 'A' if e else 'C' if p else 'D'))
    return dict(coordinate_units='mm',equipment_connections=equipment,
                pipeline_connections=pipelines,installation_points=installation,
                pipeline_types=types,warnings=list(warnings))
