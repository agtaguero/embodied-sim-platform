"""Normative small-shard writer/validator. Arrays never deserialize with pickle.
Production import workers must additionally enforce container memory/CPU quotas.
"""
from pathlib import PurePosixPath
from io import BytesIO
import hashlib,json,zipfile,math
from .models import EpisodeShardIndex
import numpy as np
MAX_BYTES=256*1024*1024
REQUIRED=('action__command','rewards','terminated','truncated','sim_time_ns')
def pack_episode(metadata,arrays):
    for a in arrays.values():
        if np.asarray(a).dtype.hasobject:raise ValueError('object dtype forbidden')
    t=len(arrays['action__command'])
    version='v2' if metadata.get('execution_provenance') is not None else 'v1'
    meta=dict(metadata,T=t,format_version='internal.episode.'+version)
    data=BytesIO();np.savez_compressed(data,**arrays);raw=data.getvalue()
    index={'storage_format_id':'internal.episode_shard.'+version,'episodes':[dict(meta,array_file='episodes/000000.npz',array_sha256=hashlib.sha256(raw).hexdigest())]}
    out=BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_STORED) as z:
        z.writestr('index.json',json.dumps(index,ensure_ascii=False,sort_keys=True,separators=(',',':')))
        z.writestr('episodes/000000.npz',raw)
    blob=out.getvalue();validate_shard(blob);return blob

def safe_names(z,max_size):
    infos=z.infolist()
    if len(infos)>4096 or sum(x.file_size for x in infos)>max_size:raise ValueError('archive expansion limit')
    names=[i.filename for i in infos]
    if len(names)!=len(set(names)):raise ValueError('duplicate archive entry')
    for i in infos:
        p=PurePosixPath(i.filename)
        if p.is_absolute() or '..' in p.parts or '\\' in i.filename or i.flag_bits&1 or (i.external_attr>>16)&0o170000==0o120000:raise ValueError('unsafe ZIP path/type')
    return names

def validate_shard(blob):
    if len(blob)>MAX_BYTES:raise ValueError('shard exceeds 256 MiB')
    with zipfile.ZipFile(BytesIO(blob)) as outer:
        names=safe_names(outer,MAX_BYTES)
        if 'index.json' not in names:raise ValueError('index missing')
        index=EpisodeShardIndex.model_validate_json(outer.read('index.json')).model_dump(mode='json')
        if index['storage_format_id'] not in ('internal.episode_shard.v1','internal.episode_shard.v2'):raise ValueError('unsupported format')
        ids=set();expanded=0
        for ep in index['episodes']:
            for field in ('episode_id','task_release_id','io_profile_id','source_family_id','split','T','array_file','array_sha256'):
                if field not in ep:raise ValueError('metadata missing '+field)
            if ep['episode_id'] in ids:raise ValueError('duplicate episode')
            ids.add(ep['episode_id'])
            if ep['split'] not in ('TRAIN','DEV','TEST'):raise ValueError('invalid split')
            raw=outer.read(ep['array_file'])
            if hashlib.sha256(raw).hexdigest()!=ep['array_sha256']:raise ValueError('array hash mismatch')
            with zipfile.ZipFile(BytesIO(raw)) as inner:
                safe_names(inner,MAX_BYTES)
                for entry in inner.infolist():
                    with inner.open(entry) as stream:
                        version=np.lib.format.read_magic(stream)
                        if version==(1,0):shape,order,dtype=np.lib.format.read_array_header_1_0(stream)
                        elif version==(2,0):shape,order,dtype=np.lib.format.read_array_header_2_0(stream)
                        else:raise ValueError('unsupported NPY version')
                        if dtype.hasobject or len(shape)>8 or any(d<0 for d in shape):raise ValueError('unsafe NPY header')
                        nbytes=math.prod(shape)*dtype.itemsize
                        if nbytes>MAX_BYTES or nbytes!=entry.file_size-stream.tell():raise ValueError('NPY length mismatch')
                expanded+=sum(i.file_size for i in inner.infolist())
                if expanded>MAX_BYTES:raise ValueError('nested NPZ expansion limit')
            with np.load(BytesIO(raw),allow_pickle=False) as data:
                if any(k not in data for k in REQUIRED) or not any(k.startswith('obs__') for k in data.files):raise ValueError('required array missing')
                t=ep['T']
                previous_end=0
                for stage in ep['stage_ranges']:
                    if stage['start_step']<previous_end or stage['end_step_exclusive']>t:raise ValueError('invalid stage boundaries')
                    previous_end=stage['end_step_exclusive']
                if ep['object_poses_array_name'] and ep['object_poses_array_name'] not in data.files:raise ValueError('object poses array missing')
                if not isinstance(t,int) or t<1:raise ValueError('T must be positive')
                for k in data.files:
                    a=data[k]
                    if a.dtype.hasobject:raise ValueError('object dtype forbidden')
                    expected=t+1 if k.startswith('obs__') or k=='sim_time_ns' or (index['storage_format_id'].endswith('.v2') and k.startswith('state__')) else t
                    if a.ndim<1 or len(a)!=expected:raise ValueError('T+1/T mismatch: '+k)
                    if np.issubdtype(a.dtype,np.floating) and not np.isfinite(a).all():raise ValueError('nonfinite data')
                if data['action__command'].dtype!=np.dtype('float32'):raise ValueError('action dtype FLOAT32 required')
                if data['terminated'].dtype!=np.dtype('bool') or data['truncated'].dtype!=np.dtype('bool'):raise ValueError('terminal dtype BOOL required')
                if data['sim_time_ns'].dtype!=np.dtype('int64') or data['sim_time_ns'][0]!=0 or np.any(np.diff(data['sim_time_ns'])<=0):raise ValueError('invalid simulation time')
                ends=data['terminated']|data['truncated']
                if np.any(ends[:-1]) or not ends[-1]:raise ValueError('one completed episode per entry')
        return index
