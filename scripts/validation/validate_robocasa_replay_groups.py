"""Check native RoboCasa replay episodes in compatible LeRobot v3 groups.

Offline validation only. Each ZIP contains a view of its parent, with original
NPZ and episode metadata. No new native admission or live dataset is published.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.data_assets.dataset import atomic_json, iter_episodes, publish_dataset, read_json, read_manifest
from local_platform.data_assets.lerobot_schema import feature_mapping, nominal_fps
from local_platform.generation.export_identity import verify_code_identity
from local_platform.generation.exports import write_lerobot
from local_platform.native.content import digest, file_digest
from scripts.validation.resource_pool import diagnostic_lease


PROVIDERS = {
    "robocasa-source-replay-audit.v2": "robocasa_source_replay",
    "robocasa-registry-replay-audit.v1": "robocasa_registry_source_replay",
}


def groups(directory, manifest, audit):
    """Verify the parent before partitioning, so a split error cannot disappear."""
    provider = PROVIDERS.get(audit.get("schema_version"))
    records = audit.get("episodes")
    source = manifest["execution"]["official_source"]
    if (not provider or audit.get("status") != "passed" or audit.get("dataset_sha256") != manifest["sha256"]
            or audit.get("source_sha256") != source["source"]["sha256"]
            or audit.get("source_manifest_sha256") != source["manifest_sha256"]
            or audit.get("full_source_execution") is not True
            or manifest["status"] != "READY" or manifest.get("native_success_verified") is not True
            or manifest.get("quality_origin") != "native_generation" or manifest.get("purpose") != "DATASET"
            or not manifest["episodes"] or not isinstance(records, list)
            or len(records) != manifest["accepted_episodes"]):
        raise ValueError("Expected the full native replay dataset and its original command audit")
    result, seen, families = {}, set(), set()
    for entry, record, (meta, arrays) in zip(manifest["episodes"], records, iter_episodes(directory, manifest), strict=True):
        quality, origin = meta["quality"], meta["provenance"]
        candidate, family = meta["candidate_id"], meta["source_family_id"]
        if (candidate in seen or not family or family in families or meta["task_id"] != manifest["task_id"]
                or meta["split"] != manifest["split"] or meta["split"] != entry["split"]
                or entry["candidate_id"] != candidate or record["candidate_id"] != candidate
                or family != entry["source_family_id"] or family != record["source_family_id"]
                or meta["T"] != entry["T"] or meta["T"] != record["steps"]
                or origin["provider"] != provider or origin["source_episode"] != record["source_episode"]
                or origin["generation_spec_sha256"] != manifest["plan_sha256"]
                or origin["source_sha256"] != audit["source_sha256"]
                or record.get("initial_state_exact") is not True or record.get("final_native_success") is not True
                or not all(quality.get(key) is True for key in ("accepted", "native_success", "all_source_commands_executed"))):
            raise ValueError("Inconsistent replay episode, split, source or quality")
        seen.add(candidate)
        families.add(family)
        profile = meta["profile"]
        # Use exactly the same three inputs as the single-dataset official reader.
        key = digest([feature_mapping(arrays), digest(profile), nominal_fps(profile, arrays["sim_time_ns"])])
        result.setdefault(key, []).append(entry)
    if audit["exact_original_commands"] != sum(item["T"] for item in manifest["episodes"]):
        raise ValueError("Command count differs from original replay audit")
    return result


def check_archive(path, view, proof, code):
    with zipfile.ZipFile(path) as archive:
        if (archive.testzip() or json.loads(archive.read("provenance/native/manifest.json")) != view
                or json.loads(archive.read("provenance/export.json")) != proof):
            raise ValueError("LeRobot archive differs from the verified export")
    if (proof.get("verified") is not True or proof["export_code_sha256"] != code
            or proof["dataset_sha256"] != view["sha256"] or proof["action_conversion"] != "none"
            or proof["frames"] != sum(entry["T"] for entry in view["episodes"])
            or proof["episodes"] != len(view["episodes"])
            or [row["metadata"]["sha256"] for row in proof["episode_provenance"]]
            != [entry["sha256"] for entry in view["episodes"]]):
        raise ValueError("Incomplete official reader verification")


def validate(directory, audit, output, lease, seconds):
    deadline = time.monotonic() + seconds
    manifest = read_manifest(directory)
    code = manifest["execution"]["lerobot_export_code_sha256"]
    verify_code_identity(code)
    grouped = groups(directory, manifest, audit)
    if output.resolve().is_relative_to(directory.resolve()):
        raise ValueError("Use an output outside the input dataset")
    output.mkdir()
    reports = []
    for index, (key, entries) in enumerate(grouped.items()):
        lease.assert_current()
        name = f"group-{index:04d}"
        descriptor = dict(id=name, status="READY", task_id=manifest["task_id"], recipe_id=manifest["recipe_id"],
                          split=manifest["split"], plan_sha256=manifest["plan_sha256"], quality_origin="derived_subset",
                          parent_dataset_id=manifest["id"], parent_dataset_sha256=manifest["sha256"])
        with tempfile.TemporaryDirectory(dir=output) as temp:
            view = publish_dataset(directory, temp, descriptor, [entry["path"] for entry in entries])
            if view["episodes"] != entries or not view["export_summary"]["lerobot_v3"]["supported"]:
                raise ValueError("Replay group differs from source or is incompatible with LeRobot v3")
            archive = output / (name + ".zip")
            remaining = int(deadline - time.monotonic())
            if remaining < 1:
                raise TimeoutError("Grouped replay export exceeded its validation deadline")
            proof = write_lerobot(Path(temp) / name, archive, lease=lease, max_wall_seconds=remaining,
                                  frozen_code_sha256=code)
            check_archive(archive, view, proof, code)
            reports.append(dict(file=archive.name, sha256=file_digest(archive), bytes=archive.stat().st_size,
                                schema_sha256=key, subset_sha256=view["sha256"], episodes=proof["episodes"],
                                frames=proof["frames"], members=[entry["sha256"] for entry in entries]))
    lease.assert_current()
    if time.monotonic() > deadline:
        raise TimeoutError("Grouped replay export exceeded its validation deadline")
    verify_code_identity(code)
    if read_manifest(directory) != manifest:
        raise ValueError("Parent changed during replay validation")
    result = dict(schema_version="robocasa-replay-export-groups.v1", status="passed",
                  dataset_sha256=manifest["sha256"], command_audit_sha256=digest(audit),
                  export_code_sha256=code, split=manifest["split"], native_qualification=False,
                  episodes=manifest["accepted_episodes"], frames=audit["exact_original_commands"], groups=reports)
    atomic_json(output / "report.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--command-audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New private directory outside the dataset")
    parser.add_argument("--max-wall-seconds", type=int, default=1800)
    args = parser.parse_args()
    if args.max_wall_seconds < 1 or args.output.resolve().is_relative_to(args.dataset.resolve()):
        parser.error("Use a positive time budget and a separate output directory")
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    with tempfile.TemporaryDirectory(dir=args.output.parent) as work:
        with diagnostic_lease(Path(work), "robocasa-replay-groups", mode="cpu_shared", cpu_threads=1) as lease:
            result = validate(args.dataset, read_json(args.command_audit), args.output, lease, args.max_wall_seconds)
    print(json.dumps(dict(status=result["status"], episodes=result["episodes"], groups=len(result["groups"]))))


if __name__ == "__main__":
    main()
