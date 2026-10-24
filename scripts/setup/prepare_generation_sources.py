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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_id", choices=[source["id"] for source in definitions()])
    parser.add_argument("--runtime-root", type=Path, default=ROOT)
    parser.add_argument("--archive", type=Path, help="Existing archive; still requires the exact registered checksum")
    args = parser.parse_args()
    identity = prepare(args.source_id, args.runtime_root, archive_path=args.archive)
    print(json.dumps({"source_id": args.source_id, "directory": identity["directory"],
                      "episodes": len(identity["episodes"]), "files": identity["files"]}, indent=2))


if __name__ == "__main__":
    main()
