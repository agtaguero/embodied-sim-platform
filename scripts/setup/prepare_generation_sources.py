#!/usr/bin/env python3
"""Download and verify an allowlisted official source, without starting simulators."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def retain_original(identity, archive):
    """Keep the full ZIP release, including members outside replay's subset."""
    from local_platform.generation.source_replay import checked_file
    from local_platform.robodojo.artifacts import safe_target
    source = identity['source']
    if source['archive'] != 'zip':
        return None  # Installed HDF5 is already the complete official object.
    directory = Path(identity['directory']).resolve(strict=True)
    target = safe_target(directory, 'source.zip')
    if target.exists():
        checked_file(target, source, fresh=True)
        return target
    if not archive.exists():
        return None  # Existing legacy installations need no forced redownload.
    checked_file(archive, source, fresh=True)
    with tempfile.NamedTemporaryFile(dir=directory, prefix='.original-', delete=False) as output:
        temporary = Path(output.name)
        try:
            with archive.open('rb') as stream:
                shutil.copyfileobj(stream, output, 1024**2)
            output.flush(); os.fsync(output.fileno())
            checked_file(temporary, source, fresh=True)
            os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return target


def main():
    from local_platform.generation.source_replay import definitions, prepare
    from local_platform.generation.source_replay_libero_suites.source import definitions as suite_definitions, prepare as prepare_suite
    parser = argparse.ArgumentParser(description=__doc__)
    suite_ids = {source["id"] for source in suite_definitions()}
    parser.add_argument("source_id", choices=[source["id"] for source in definitions()] + sorted(suite_ids))
    parser.add_argument("--runtime-root", type=Path, default=ROOT)
    parser.add_argument("--archive", type=Path, help="Existing archive; still requires the exact registered checksum")
    args = parser.parse_args()
    prepare_source = prepare_suite if args.source_id in suite_ids else prepare
    identity = prepare_source(args.source_id, args.runtime_root, archive_path=args.archive)
    archive = args.archive or args.runtime_root / '.cache/downloads/source-replay' / (args.source_id+'.zip')
    original = retain_original(identity, archive)
    print(json.dumps({"source_id": args.source_id, "directory": identity["directory"],
                      "episodes": len(identity["episodes"]), "files": identity["files"],
                      "original_archive": str(original) if original else None}, indent=2))


if __name__ == "__main__":
    main()
