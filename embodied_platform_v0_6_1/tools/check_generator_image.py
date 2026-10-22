"""Run inside candidate image; metadata only, no installation or download."""
import argparse,json
from pathlib import Path
from embodied_contracts.models import GeneratorBuildManifest,RunSpec
from embodied_contracts.generator_packages import *
def main():
    p=argparse.ArgumentParser();p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--lock',type=Path);p.add_argument('--base-lock',type=Path);p.add_argument('--wheel-dir',type=Path)
    p.add_argument('--wheels-only',action='store_true');p.add_argument('--run-spec',type=Path);a=p.parse_args()
    m=GeneratorBuildManifest.model_validate_json(a.manifest.read_bytes());lock=a.lock.read_bytes() if a.lock else None
    if m.dependency_lock_ref:
        if lock is None:p.error('--lock required')
        verify_bytes(lock,m.dependency_lock_ref,'full lock')
    if a.base_lock:
        if lock is None:p.error('--lock required with --base-lock')
        verify_base_lock_subset(a.base_lock.read_bytes(),lock)
    if a.wheels_only:
        if not a.wheel_dir:p.error('--wheel-dir required')
        verify_manifest_wheels(m,a.wheel_dir,lock)
    else:
        if a.run_spec:verify_runtime_manifest(RunSpec.model_validate_json(a.run_spec.read_bytes()).runtime,m)
        verify_installed(m)
    print(json.dumps({'result':'PASS','check':'wheels' if a.wheels_only else 'installed-metadata','runtime_bundle_release_id':m.runtime_bundle_release_id,'generator_ids':m.generator_ids}))
if __name__=='__main__':main()
