"""Bounded installed-runtime metadata without simulator or model imports."""
import hashlib
import json
from pathlib import Path
import subprocess


def runtime_identity(python):
    # Metadata only, in isolated Python: do not import jax/torch/SAPIEN here.
    code = ("import importlib.metadata as m,json,sys,pathlib; "
            "ds=list(m.distributions()); "
            "print(json.dumps({'python':sys.executable,'python_version':sys.version.split()[0],"
            "'versions':{d.metadata['Name'].lower().replace('_','-'):d.version for d in ds},"
            "'metadata_files':sorted({str(pathlib.Path(d._path)/n) for d in ds "
            "for n in ('METADATA','RECORD','direct_url.json') if (pathlib.Path(d._path)/n).is_file()})}))")
    result = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True,
                            timeout=30, check=True)
    if len(result.stdout) > 2 * 1024**2:
        raise ValueError("Runtime metadata exceeds qualification budget")
    value = json.loads(result.stdout)
    executable_hash = hashlib.sha256()
    with Path(value["python"]).resolve().open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            executable_hash.update(block)
    value["executable_sha256"] = executable_hash.hexdigest()
    return value
