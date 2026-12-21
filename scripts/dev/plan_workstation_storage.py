"""Project an empty S3 workstation or a first restore without opening any stored payload."""

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess

from local_platform.cluster_execution.models import resource_quantity
from local_platform.execution_capacity.resources import Resources
from local_platform.migration.artifacts import snapshot_files
from local_platform.migration.snapshot import read_manifest
from scripts.dev.check_workstation_disk import inspect_mount, physical_disks
from scripts.dev.cluster_quota import quota_limit


ROLES = ("api", "orchestrator", "web")
ACTIVE = ("node", "postgres", "objects", "controller")


def quantity(value):
    amount = resource_quantity(value)
    if amount < 1 or int(amount) != amount:
        raise ValueError("Expected a positive whole count or storage quantity")
    return int(amount)


def file_sizes(by_path):
    """Use the same validated path inventory for a single estimate and for snapshot comparisons."""
    objects, artifacts = {}, {}
    expanded = 0
    for row in by_path.values():
        digest, size, kind = row["sha256"], row["bytes"], row["kind"]
        if kind not in {"artifact", "document"}:
            raise ValueError("Unknown file kind in the migration snapshot")
        objects[digest] = size
        if kind == "artifact":
            expanded += size
            artifacts[digest] = size
    # The controller hydrates artifacts per path. The initial S3 import includes
    # documents and deduplicates all files by SHA-256 within this snapshot.
    return {
        "paths": len(by_path), "objects": len(objects), "controller_bytes": expanded,
        "controller_unique_bytes": sum(artifacts.values()), "object_bytes": sum(objects.values()),
        "largest_object_bytes": max(objects.values(), default=0),
    }


def workspace(values):
    config = values["clusterConfiguration"]
    claim = values.get("controllerDataClaim")
    jobs = values.get("workloadNamespace")
    if (config.get("artifact_backend") != "s3" or config.get("input_storage_classes") or config.get("volumes")
            or not isinstance(claim, str) or not claim.strip() or not isinstance(jobs, str) or not jobs.strip()
            or config.get("namespace") != jobs):
        raise ValueError("Supply an S3 site with a controller PVC and separate job namespace using ephemeral storage")
    controls = {}
    for role in ROLES:
        replicas = values["replicas"][role]
        if type(replicas) is not int or replicas < 1:
            raise ValueError("All control deployments require a positive replica count")
        limit = quantity(values["resources"][role]["limits"]["ephemeral-storage"])
        controls[role] = replicas * limit

    profiles = config["profiles"]
    worker = values.get("workerQuota", {})
    if not isinstance(worker, dict) or set(worker) - {"priorityClasses", "hard"}:
        raise ValueError("Expected workerQuota.priorityClasses and workerQuota.hard")
    classes = worker.get("priorityClasses", [])
    namespace = values.get("namespaceQuota", {})
    hard = worker.get("hard", {})
    if (not isinstance(profiles, list) or not profiles or not isinstance(namespace, dict) or "hard" in namespace
            or not isinstance(hard, dict) or not isinstance(classes, list) or (hard and not classes)
            or not all(isinstance(k, str) and k.strip() for k in classes)):
        raise ValueError("Expected worker profiles, scoped priority classes and flat quota maps")
    for group, entries in (("workerQuota", hard), ("namespaceQuota", namespace)):
        for key, value in entries.items():
            quota_limit(group, key, value)
    requests = [Resources.from_dict(p["resources"]).ephemeral_storage_mib * 2**20 for p in profiles]
    pod_caps = [quantity(namespace[k]) for k in ("pods", "count/pods") if k in namespace]
    if "pods" in hard:
        pod_limit = quantity(hard["pods"])
        if all(p.get("placement", {}).get("priorityClassName") in classes for p in profiles):
            pod_caps.append(pod_limit)
    caps = [quantity(namespace[k]) for k in ("ephemeral-storage", "requests.ephemeral-storage",
                                            "limits.ephemeral-storage") if k in namespace]
    if pod_caps:
        caps.append(min(pod_caps) * max(requests))
    if not caps or min(caps) < max(requests):
        raise ValueError("Require a worker storage or Pod quota covering all profiles and the largest job")
    # A single rollout can retain terminating old Pods alongside new replicas.
    # Do not assume the dispatch counter excludes still-terminating workers.
    return {
        "steady_by_role": controls, "steady": sum(controls.values()),
        "worker_budget": min(caps), "largest_job": max(requests), "additional_rollout": sum(controls.values()),
    }


def observe(volumes):
    devices, uuids = set(), set()
    observed = {}
    for name, spec in volumes.items():
        stop, warning = quantity(spec["stop"]), quantity(spec["warning"])
        current = inspect_mount(Path(spec["mount"]), spec["uuid"], stop, warning)
        disks = physical_disks(current["source"])
        if current["device"] in devices or current["uuid"] in uuids or not disks:
            raise ValueError("Record each filesystem once and verify its underlying disks")
        devices.add(current["device"])
        uuids.add(current["uuid"])
        observed[name] = {"free": current["available_bytes"], "warning": warning, "stop": stop, "disks": disks}
    return observed


def project(manifest, values, layout):
    """All disk amounts are incremental bytes on top of current filesystem use."""
    if layout["schema"] != "sim-platform-workstation-storage.v1":
        raise ValueError("Unsupported storage layout")
    observed = observe(layout["volumes"])
    files = file_sizes({} if manifest is None else snapshot_files(manifest))
    scratch = workspace(values)
    transient = layout["ephemeral"]
    zones = layout["growth"]
    if (not {*ACTIVE, "backup"}.issubset(zones) or transient not in observed or
            any(entry["volume"] not in observed for entry in zones.values())):
        raise ValueError("Select a verified filesystem for every required zone")
    # A joint backup includes the content-addressed controller vault plus a
    # separate version-preserving object replica. Include the planned SQL
    # allowance as a placeholder for pg_dump, with actual peak checked separately.
    minimum = {"controller": files["controller_bytes"], "objects": files["object_bytes"],
               "backup": files["controller_unique_bytes"] + files["object_bytes"] + quantity(zones["postgres"]["budget"])}
    fixed = Counter()
    undersized = {}
    for name, entry in zones.items():
        growth = quantity(entry["budget"])
        fixed[entry["volume"]] += growth
        if minimum.get(name, 0) > growth:
            undersized[name] = minimum[name] - growth
    recovery = observed[zones["backup"]["volume"]]["disks"]
    shared = [key for key in ACTIVE if recovery & observed[zones[key]["volume"]]["disks"]]
    demands = {
        "idle": scratch["steady"],
        "jobs": scratch["steady"] + scratch["worker_budget"],
        "drained_rollout": scratch["steady"] + scratch["additional_rollout"],
        "overlap": scratch["steady"] + scratch["worker_budget"] + scratch["additional_rollout"],
    }
    disks = {}
    drained_ok = not shared and not undersized
    for name, current in observed.items():
        projected = {stage: current["free"] - fixed[name] - (size if name == transient else 0)
                     for stage, size in demands.items()}
        warning = {stage: max(0, current["warning"] - free) for stage, free in projected.items()}
        stop = {stage: max(0, current["stop"] - free) for stage, free in projected.items()}
        drained_ok = drained_ok and not any(warning[stage] for stage in ("idle", "jobs", "drained_rollout"))
        disks[name] = {
            "available_bytes": current["free"], "fixed_budget_bytes": fixed[name],
            "free_after_budget_bytes": projected, "stop_bytes": current["stop"], "warning_bytes": current["warning"],
            "required_free_to_warning_bytes": {
                stage: current["free"] - free + current["warning"] for stage, free in projected.items()
            },
            "shortfall_to_warning_bytes": warning, "shortfall_to_stop_bytes": stop,
            "needed_to_warning_bytes": max(warning.values()), "needed_to_stop_bytes": max(stop.values()),
        }
    return {
        "schema": "sim-platform-workstation-storage-report.v1", "mode": "empty" if manifest is None else "restore",
        "snapshot_sha256": None if manifest is None else manifest["sha256"],
        "admission": False, "payloads_checked": False, "files": files, "ephemeral_bytes": scratch,
        "backup_shares_disks_with": shared, "zone_shortfall_bytes": undersized, "minimum_bytes": minimum, "volumes": disks,
        "within_budget_if_drained": drained_ok,
        "within_budget": drained_ok and all(
            not disk["needed_to_warning_bytes"] for disk in disks.values()
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--vault", type=Path, help="Directory containing a sealed snapshot.json")
    source.add_argument("--empty", action="store_true", help="Isolated pilot without importing existing business data")
    parser.add_argument("--values", type=Path, required=True, help="Complete site Helm values as JSON")
    parser.add_argument("--layout", type=Path, required=True, help="Mount identities and new growth budgets as JSON")
    args = parser.parse_args()
    try:
        manifest = None if args.empty else read_manifest(args.vault)
        result = project(manifest, json.loads(args.values.read_bytes()), json.loads(args.layout.read_bytes()))
    except (OSError, ValueError, ArithmeticError, TypeError, KeyError, AttributeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(not result["within_budget"])


if __name__ == "__main__":
    raise SystemExit(main())
