#!/usr/bin/env python3
"""Download and verify an allowlisted official source, without starting simulators."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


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
    print(json.dumps({"source_id": args.source_id, "directory": identity["directory"],
                      "episodes": len(identity["episodes"]), "files": identity["files"]}, indent=2))


if __name__ == "__main__":
    main()
