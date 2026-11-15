#!/usr/bin/env python3
"""Read-only inventory and naming/size checks for validation evidence."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
NAME = re.compile(r"(?:validation-.+|.+-(?:plan|baseline|status))-\d{8}\.json\Z")
MAX_BYTES = 200 * 1024


def inventory(root=ROOT):
    rows = []
    for folder in (root / "docs/validation", root / "scripts/QA/evidence", root / "config/runtime-specs"):
        for path in sorted(folder.rglob("*.json")):
            if folder.name == "runtime-specs" and not any(word in path.name for word in ("validation", "evidence", "parity", "comparison")):
                continue
            name = path.stem.removeprefix("validation-")
            date = re.search(r"(?:19|20)\d{6}", name)
            rows.append({"path": str(path.relative_to(root)), "domain": name.split("-")[0],
                         "date": date.group() if date else None,
                         "kind": next((kind for kind in ("plan", "baseline", "status") if kind in name.split("-")), "result"),
                         "size_bytes": path.stat().st_size})
    return rows


def problems(root=ROOT):
    legacy = json.loads((root / "tests/fixtures/validation-legacy-files.json").read_text())["paths"]
    result = []
    for row in inventory(root):
        if not row["path"].startswith("docs/validation/") or row["path"] in legacy:
            continue
        if not NAME.fullmatch(Path(row["path"]).name):
            result.append(row["path"] + ": expected a domain, topic and YYYYMMDD date")
        if row["size_bytes"] > MAX_BYTES:
            result.append(row["path"] + ": exceeds 200 KiB; retain only concise evidence")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    value = problems(args.root) if args.check else inventory(args.root)
    print(json.dumps(value, ensure_ascii=False, indent=2))
    return int(args.check and bool(value))


if __name__ == "__main__":
    raise SystemExit(main())
