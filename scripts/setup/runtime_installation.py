"""Local installation environment and complete, independent runtime copies."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys


def installation_environment(root):
    helper = Path(__file__).resolve().parents[1] / "lib/runtime_paths.sh"
    bootstrap_environment = dict(os.environ)
    # Noninteractive Bash still reads BASH_ENV; do not execute a caller's shell
    # startup file or preload an unrelated library before the helper can run.
    for name in ("BASH_ENV", "ENV", "LD_PRELOAD"):
        bootstrap_environment.pop(name, None)
    try:
        result = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-euc",
             'source "$1"; sim_platform_runtime_paths "$2"; /usr/bin/env -0',
             "generation-installation-environment", str(helper), str(root)],
            env=bootstrap_environment, capture_output=True, check=True, timeout=30,
        )
    except subprocess.CalledProcessError as exc:
        detail = os.fsdecode(exc.stderr or b"").strip()
        raise RuntimeError(f"Unable to prepare installation environment with {helper} "
                           f"(exit {exc.returncode}): {detail}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Unable to prepare installation environment with {helper}: {exc}") from exc
    return dict(os.fsdecode(entry).split("=", 1)
                for entry in result.stdout.split(b"\0") if entry)


def project_uv(root, environment):
    uv = environment.get("UV_BIN") or environment.get("UV") or str(root / ".runtimes/tools/bin/uv")
    if not Path(uv).is_file() or not os.access(uv, os.X_OK):
        raise RuntimeError(f"Project uv is missing: {uv}. Copy an existing executable into "
                           ".runtimes/tools/bin/uv or explicitly set UV_BIN; prepare Python under "
                           ".runtimes/python before setup. No tools are downloaded automatically.")
    return uv


def materialize_runtime(root, target, donor):
    """Copy effective dependencies; never add a sibling site-packages path."""
    from scripts.dev.isolate_runtime_environments import (
        build_environment_plan, execute_environment_plan, load_exemptions, plan_sha256,
    )
    plan = build_environment_plan(root, target, None if target.exists() else donor)
    checksum = plan_sha256(plan)
    if not plan["changed"]:
        return {"changed": False, "plan_sha256": checksum}
    records = root / ".local-data/logs/setup"
    records.mkdir(parents=True, exist_ok=True)
    stem = target.name + "-isolation-" + checksum[:16]
    with (records / (stem + ".plan.json")).open("x") as stream:
        json.dump(plan, stream, indent=2); stream.write("\n")
    exemptions = load_exemptions(os.environ.get("SIM_PLATFORM_PROCESS_EXEMPTIONS"),
                                os.environ.get("SIM_PLATFORM_PROCESS_EXEMPTIONS_SHA256"))
    return execute_environment_plan(plan, checksum, records / (stem + ".jsonl"), exemptions=exemptions)


def offline_cache_miss(stderr):
    """Accept explicit uv cache-miss diagnostics, never generic resolver failures."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", stderr or "").lower()
    missing = ("not found in the cache", "not available in the cache", "not cached",
               "needs to be downloaded from a registry")
    return ("no solution found" in text and any(message in text for message in missing)
            or "network connectivity is disabled" in text
            and any(message in text for message in ("failed to download", "failed to fetch")))


def install_from_cache(command, *, environment=None):
    """Resolve without writes first; return False only for an explicit cache miss.

    A subsequent installation failure is always raised, even if its error mentions
    downloading. Never switch a partly attempted install to an online retry.
    """
    result = subprocess.run([*command, "--offline", "--dry-run"], env=environment,
                            text=True, capture_output=True)
    if result.returncode:
        if offline_cache_miss(result.stderr):
            return False
        raise subprocess.CalledProcessError(result.returncode, result.args,
                                            output=result.stdout, stderr=result.stderr)
    # uv can resolve cached registry metadata with --offline --dry-run while
    # still reporting uncached wheels. Do not start a known-incomplete install.
    plan = re.sub(r"\x1b\[[0-9;]*m", "", (result.stdout or "") + (result.stderr or ""))
    if re.search(r"(?m)^Would download [1-9][0-9]* packages?\s*$", plan):
        return False
    subprocess.run([*command, "--offline"], env=environment, check=True)
    return True


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Install from cache; exit 3 only for a confirmed missing cached package.")
    parser.add_argument("--install-from-cache", nargs=argparse.REMAINDER, required=True)
    args = parser.parse_args()
    if not args.install_from_cache:
        parser.error("An installation command is required")
    try:
        return 0 if install_from_cache(args.install_from_cache) else 3
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, file=sys.stderr, end="")
        print(f"Offline setup failed (exit {exc.returncode}); no online retry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
