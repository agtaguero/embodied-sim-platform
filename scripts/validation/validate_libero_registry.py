#!/usr/bin/env python3
"""Freeze and resume isolated LIBERO source 2-then-10 software-rendered validation."""
from pathlib import Path
import argparse
import json
import signal
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))


def main():
    from local_platform.data_assets.dataset import atomic_json, read_json
    from local_platform.generation_control.libero_registry_validation import make_plan,apply_plan
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command',required=True)
    preview = commands.add_parser('plan')
    preview.add_argument('--source-id',action='append',required=True)
    preview.add_argument('--runtime-root',type=Path,required=True)
    preview.add_argument('--directory',type=Path,required=True)
    preview.add_argument('--output',type=Path,required=True)
    preview.add_argument('--workers',type=int,help='Optional parallel source cap; default follows the resource pool')
    run = commands.add_parser('apply')
    run.add_argument('--plan',type=Path,required=True)
    run.add_argument('--resume-interrupted',action='store_true',help='Explicitly resume finite candidate ledgers, at most two attempts per phase')
    args = parser.parse_args()
    if args.command == 'plan':
        if args.output.exists():
            parser.error('Plan output already exists; preserve it and use a new filename')
        result = make_plan(args.source_id,args.runtime_root,args.directory,workers=args.workers)
        atomic_json(args.output,result)
        print(json.dumps({'sha256':result['sha256'],'sources':len(result['sources']),'limits':result['limits']}))
    else:
        def interrupted(_signum,_frame):
            raise KeyboardInterrupt('Validation supervisor received SIGTERM')
        signal.signal(signal.SIGTERM,interrupted)
        result = apply_plan(read_json(args.plan),resume_interrupted=args.resume_interrupted)
        print(json.dumps({'status':result['status'],'sources':len(result['sources'])}))
        return 0 if result['status']=='completed' else 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
