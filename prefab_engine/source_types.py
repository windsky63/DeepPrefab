"""Material descriptions take precedence; source roles stay structural facts."""
from .materials import classify_description, material_description_head


def _record_kind(source_type='', identifiers=(), skey='', description='', code=''):
    name=str(source_type).upper()
    if name.startswith('INSTRUMENT'):return 'instrument','pcf_type'
    if name.startswith('VALVE'):return 'valve','pcf_type'
    if name.startswith('PIPE'):return 'pipe','pcf_type'
    if name.startswith(('FLANGE','LAPJOINT')):return 'flange','pcf_type'
    if name in ('ELBOW','ELBOW-REDUCING','BEND'):return 'elbow','pcf_type'
    if name=='TEE-STUB':return 'branch_marker','pcf_type'
    if name=='SUPPORT':return 'support','pcf_type'
    if name=='REINFORCEMENT-PAD':return 'reinforcement_pad','pcf_type'
    if name.startswith('TEE'):return 'tee','pcf_type'
    if name.startswith('CROSS'):return 'cross','pcf_type'
    if name=='REDUCER-ECCENTRIC':return 'eccentric_reducer','pcf_type'
    if name=='REDUCER-CONCENTRIC':return 'concentric_reducer','pcf_type'
    if name.startswith('REDUCER'):return 'reducer','pcf_type'
    if name in ('OLET','ELBOLET'):return 'branch_outlet','pcf_type'
    if name=='COUPLING':
        return ('branch_outlet' if str(skey).upper().startswith('HC') or 'HALF' in str(description).upper() else 'coupling'),'pcf_type'
    if name in ('UNION','CONNECTOR'):return 'coupling','pcf_type'
    if name in ('CAP','GASKET','BOLT','WELD'):return name.lower(),'pcf_type'
    if name=='EQUIPMENT':return 'equipment','source_interface'
    if name:return 'other','source_type_unrecognized'
    numbers=set(identifiers)
    if numbers & {90,91,92,93}:return 'instrument','idf_record'
    if numbers & {75,76,80,81,82,85,86,87,88,130}:return 'valve','idf_record'
    if numbers & {100,101,102,103}:return 'pipe','idf_record'
    if numbers & {65,105,106,107}:return 'flange','idf_record'
    if numbers & {35,36,30}:return 'elbow','idf_record'
    if numbers & {41,42}:return 'branch_outlet','idf_record'
    if numbers & {45,46,47}:return 'tee','idf_record'
    if 50 in numbers:return 'cross','idf_record'
    if 55 in numbers:
        return ('eccentric_reducer' if str(skey).upper().startswith('RE') else 'concentric_reducer' if str(skey).upper().startswith('RC') else 'reducer'),'idf_record'
    for identifier,kind in ((110,'gasket'),(115,'bolt'),(120,'weld'),(125,'cap'),(126,'coupling'),(127,'coupling')):
        if identifier in numbers:return kind,'idf_record'
    return 'other','source_type_unrecognized'


STRUCTURAL_KINDS={'branch_marker','support','reinforcement_pad','gasket','bolt','weld','equipment'}
REDUCERS={'reducer','eccentric_reducer','concentric_reducer'}


def skey_kind(skey):
    text=str(skey or '').strip().upper()
    for prefix,kind in (('RE','eccentric_reducer'),('RC','concentric_reducer'),
                        ('HC','branch_outlet'),('WO','branch_outlet'),('SO','branch_outlet'),
                        ('EL','elbow'),('TE','tee'),('FL','flange'),('CP','cap'),
                        ('CO','coupling'),('PI','pipe'),('IN','instrument'),('V','valve')):
        if text.startswith(prefix):return kind
    return 'other'


def _material_kind(source_type='', identifiers=(), skey='', description='', code=''):
    record,basis=_record_kind(source_type,identifiers,skey,description,code)
    # WELD, TEE-STUB, SUPPORT etc. are input record roles, not material nouns.
    if record in STRUCTURAL_KINDS:return record,basis
    described=classify_description(description);fallback=skey_kind(skey)
    if described!='other':
        if described=='reducer':
            if fallback in REDUCERS and fallback!='reducer':return fallback,'description_regex+skey_subtype'
            if record in REDUCERS and record!='reducer':return record,'description_regex+record_subtype'
        return described,'description_regex'
    if fallback!='other':return fallback,'skey_fallback'
    return record,basis


def component_kind(source_type='', identifiers=(), skey='', description='', code=''):
    """Rule-facing role; a material name cannot erase source topology.

    A pipe material can be bent or used in a fabricated branch. Keep that
    source role pending geometry verification instead of inventing a straight
    length, merging its joints or dropping a branch connection.
    """
    material,basis=_material_kind(source_type,identifiers,skey,description,code)
    record,_=_record_kind(source_type,identifiers,skey,description,code)
    name=str(source_type).upper()
    shaped={'elbow','tee','branch_outlet','cross'}|REDUCERS
    if (material=='pipe' and record in shaped
            or name=='PIPE-FIXED' and material!=record
            or name=='PIPE' and material=='flange' and 'WELDED' in str(description).upper()
                and 'WITH PIPE' in str(description).upper()
            or name in ('OLET','ELBOLET') and material in ('flange','coupling')):
        return record,basis+'+source_geometry_role'
    return material,basis


def type_evidence(source_type='', identifiers=(), skey='', description='', code=''):
    kind,basis=component_kind(source_type,identifiers,skey,description,code)
    material,material_basis=_material_kind(source_type,identifiers,skey,description,code)
    record,record_basis=_record_kind(source_type,identifiers,skey,description,code)
    fallback=skey_kind(skey)
    compatible=lambda a,b:a==b or a=='other' or b=='other' or 'reducer' in (a,b) and a in REDUCERS and b in REDUCERS
    return dict(description_head=material_description_head(description),description_kind=classify_description(description),
                skey_kind=fallback,source_kind=record,source_basis=record_basis,selected_kind=kind,basis=basis,
                material_kind=material,material_basis=material_basis,geometry_role=kind,
                classification_status=('unconfirmed' if material=='other' else
                    'material_description_geometry_pending' if kind!=material else 'classified'),
                source_conflict=record not in STRUCTURAL_KINDS and not compatible(material,record),
                skey_conflict=record not in STRUCTURAL_KINDS and not compatible(material,fallback))
