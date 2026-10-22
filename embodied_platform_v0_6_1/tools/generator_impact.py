"""Direct references only; never auto-upgrades images."""
import argparse,json
from pathlib import Path
from embodied_contracts.models import RuntimeBundleRelease
from embodied_contracts.generator_packages import affected_runtimes,validate_catalog_inventory
p=argparse.ArgumentParser();p.add_argument('--catalog',type=Path,required=True);p.add_argument('--generator-release',required=True);a=p.parse_args()
rs=[RuntimeBundleRelease.model_validate(x) for x in json.loads(a.catalog.read_text()) if x.get('kind')=='runtimes']
validate_catalog_inventory(rs)
print(json.dumps({'generator_release_id':a.generator_release,'runtime_release_ids':affected_runtimes(rs,a.generator_release),'auto_upgrade':False},indent=2))
