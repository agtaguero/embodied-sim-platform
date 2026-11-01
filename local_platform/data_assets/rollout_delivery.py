"""Bounded CPU-only immutable rollout ZIP delivery worker."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import zipfile
from .acquisition_io import stamp


def archive(directory, report, expected, destination):
    from ..model_generation.dataset import validate_rollout
    from .rollouts import fd_stamp
    fingerprints={item['path']:stamp(directory/item['path']) for item in report['files']}
    if validate_rollout(directory,expected)!=report:
        raise ValueError('Rollout differs from frozen delivery inventory')
    total=sum(item['size_bytes'] for item in report['files'])
    limit=total+1024**2
    resource.setrlimit(resource.RLIMIT_FSIZE,(limit,limit))
    with zipfile.ZipFile(destination,'x',compression=zipfile.ZIP_STORED,allowZip64=True) as output:
        for item in report['files']:
            source=directory/item['path']; before=fingerprints[item['path']]
            if stamp(source)!=before: raise ValueError('Rollout changed before archive')
            fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW)
            with os.fdopen(fd,'rb') as incoming, output.open(item['path'],'w',force_zip64=True) as outgoing:
                if fd_stamp(incoming.fileno())!=before: raise ValueError('Rollout changed on open')
                checksum=hashlib.sha256(); remaining=item['size_bytes']
                while remaining:
                    data=incoming.read(min(1024*1024,remaining))
                    if not data: raise ValueError('Rollout file truncated')
                    outgoing.write(data);checksum.update(data);remaining-=len(data)
                if incoming.read(1) or checksum.hexdigest()!=item['sha256'] or fd_stamp(incoming.fileno())!=before:
                    raise ValueError('Rollout changed during archive')
    if any(stamp(directory/item['path'])!=fingerprints[item['path']] for item in report['files']):
        raise ValueError('Rollout changed during delivery')
    if destination.stat().st_size>limit: raise ValueError('Archive exceeds bounded overhead')
    checksum=hashlib.sha256()
    with destination.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): checksum.update(block)
    return {'sha256':checksum.hexdigest(),'size_bytes':destination.stat().st_size,'format':'zip'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--expected',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--destination',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    os.environ['CUDA_VISIBLE_DEVICES']=''
    resource.setrlimit(resource.RLIMIT_AS,(2*1024**3,2*1024**3))
    resource.setrlimit(resource.RLIMIT_CPU,(120,125))
    resource.setrlimit(resource.RLIMIT_NOFILE,(64,64))
    try:
        if args.expected.stat().st_size>65536 or args.report.stat().st_size>1024**2:
            raise ValueError('Delivery metadata exceeds bound')
        result=archive(args.directory,json.loads(args.report.read_bytes()),json.loads(args.expected.read_bytes()),args.destination)
        value={'ok':True,'result':result}
    except Exception as exc:
        value={'ok':False,'error':str(exc)[:500]}
    with args.output.open('x') as output: json.dump(value,output)
    return 0 if value['ok'] else 1


if __name__=='__main__':
    raise SystemExit(main())
