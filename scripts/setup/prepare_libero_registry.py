#!/usr/bin/env python3
"""Preview or resume a bounded stage of fixed official LIBERO source installs."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main(argv=None):
    from local_platform.data_assets.dataset import atomic_json, read_json
    from local_platform.generation.libero_registry_prepare import GIB, apply_plan, make_plan
    from local_platform.generation.libero_registry_sources import definitions, registry
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    create = actions.add_parser('plan', help='Write a reviewable immutable download plan; no network access')
    create.add_argument('--source-id', action='append', default=[])
    create.add_argument('--suite', choices=['libero_10','libero_90','libero_spatial','libero_object','libero_goal'])
    create.add_argument('--runtime-root', type=Path, default=ROOT)
    create.add_argument('--output', type=Path, required=True)
    for option, default in [('max-source-bytes',8*GIB),('max-network-bytes',12*GIB),
                            ('minimum-free-bytes',100*GIB),('other-reserved-bytes',79*GIB),
                            ('output-reserved-bytes',4*GIB),('max-seconds-per-file',3600),('max-total-seconds',14400)]:
        create.add_argument('--'+option, type=int, default=default)
    apply = actions.add_parser('apply', help='Resume the selected plan; preserves all valid data and failed partials')
    apply.add_argument('--plan', type=Path, required=True)
    apply.add_argument('--state', type=Path, required=True)
    actions.add_parser('list', help='List fixed source ids without downloading them')
    args = parser.parse_args(argv)
    if args.action == 'list':
        print(json.dumps({'sources':[{k:s[k] for k in ('id','task_id','size_bytes','sha256')} for s in definitions()]}, indent=2))
        return 0
    if args.action == 'plan':
        if args.output.exists() or args.output.is_symlink():
            parser.error('Plan output exists; preserve it and choose a new output path')
        selected = args.source_id
        if args.suite:
            selected += [e['source']['id'] for e in registry()['entries'] if e['suite']==args.suite and 'source' in e]
        limits = {k:getattr(args,k) for k in ('max_source_bytes','max_network_bytes','minimum_free_bytes',
            'other_reserved_bytes','output_reserved_bytes','max_seconds_per_file','max_total_seconds')}
        plan = make_plan(selected, args.runtime_root, **limits)
        atomic_json(args.output, plan)
        print(json.dumps({'plan':str(args.output.resolve()), 'sha256':plan['sha256'], 'source_count':len(selected),
                          'source_bytes':plan['source_bytes'], 'limits':plan['limits'], 'network_started':False}, indent=2))
        return 0
    result = apply_plan(read_json(args.plan), args.state)
    print(json.dumps(result, indent=2))
    return 0 if result['status']=='completed' else 1


if __name__=='__main__':
    raise SystemExit(main())
