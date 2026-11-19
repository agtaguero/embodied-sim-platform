#!/usr/bin/env python3
"""NumPy-only initial/terminal predicate audit for two scoped RoboTwin experts.

This checks recorded semantic bindings, direct command caches and original
actor-origin predicates. It does not replay physics, validate RGB, reconstruct
intermediate success, or independently observe the producer's entity handles.
The original validator report is a required evidence anchor, not a signature.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
PROVIDER = "robotwin_semantic_roles_expert"
SCHEMA = "robotwin-semantic-roles.v1"
# The pinned task sets 1 / 250 seconds. SAPIEN 3's PhysX scene returns that
# timestep as binary32 widened to Python float; the recorder uses that exact
# value for both profile frequency and integer nanosecond frame timestamps.
NATIVE_TIMESTEP_SECONDS = float(np.float32(1.0 / 250))
NATIVE_PHYSICS_FREQUENCY_HZ = 1.0 / NATIVE_TIMESTEP_SECONDS
ROLES = {"move_playingcard_away": {"playingcards"}, "place_container_plate": {"container", "plate"}}
MODELS = {"playingcards": {"081_playingcards": {0, 1, 2}},
          "container": {"002_bowl": {1, 2, 3, 5}, "021_cup": {1, 2, 3, 4, 5, 6, 7}},
          "plate": {"003_plate": {0}}}
DISPLAY_FIELDS = {"execution", "identity_sha256", "available", "reason", "validation_status", "validation_evidence",
                  "dependencies_ready", "dependency_reason", "validation_accepted_episodes",
                  "validation_target_episodes", "validation_quantity_shortfall", "validation_note"}
SCOPE = ("Recorded initial/terminal actor-origin predicates and direct gripper command caches; "
         "semantic mapping is supplied by the pinned recorder, not independently observed native handles. "
         "Storage hashes, declared arrays, T+1 and the recipe's native physics clock are checked. "
         "No physics replay, RGB content audit, intermediate predicate or motion-plan verification.")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


RUNTIME_ROOT_TOKEN = "<runtime-root>"


def location_independent(value, root):
    """Independent copy of the catalog rule: replace the runtime root, keep everything else."""
    prefixes = sorted({str(root).rstrip("/"), os.path.realpath(root).rstrip("/")} - {""}, key=len, reverse=True)

    def convert(item):
        if isinstance(item, dict):
            result = {}
            for key, entry in item.items():
                key = convert(key)
                require(key not in result, "Identity paths collide after removing the runtime root")
                result[key] = convert(entry)
            return result
        if isinstance(item, list):
            return [convert(entry) for entry in item]
        if isinstance(item, str):
            for prefix in prefixes:
                if item == prefix or item.startswith(prefix + "/"):
                    return RUNTIME_ROOT_TOKEN + item[len(prefix):]
        return item
    return convert(value)


def recipe_identity(recipe, execution):
    value = {"recipe": recipe, "execution": execution}
    root = execution.get("runtime_root")
    return digest(location_independent(value, root) if isinstance(root, str) and root else value)


def integer(value, name, low=0):
    require(type(value) is int and value >= low, "Invalid integer: " + name)
    return value


def seed_for(master, index):
    return int.from_bytes(hashlib.sha256(f"native-generation-v1:{master}:{index}".encode()).digest()[:4], "big")


def validate_spec(spec):
    require(isinstance(spec, dict) and spec.get("schema_version") == "generation-plan.v1", "Invalid spec schema")
    require(spec.get("sha256") == digest({k: v for k, v in spec.items()
                                          if k not in {"sha256", "resume", "runtime_job_id"}}), "Spec checksum differs")
    require(spec.get("status") == "READY" and not spec.get("source"), "Spec is not a fresh native plan")
    require(spec.get("resume", {"completed_indices": [], "accepted_episodes": 0}) ==
            {"completed_indices": [], "accepted_episodes": 0}, "Resumed candidates are outside this audit")
    recipe, request, execution = spec["recipe"], spec["request"], spec["execution"]
    task = recipe.get("task_id")
    modes = {"1.1.0": "native_dense_joint_position_velocity", "2.0.0": "xpolicylab_next_frame"}
    require(recipe.get("release") in modes, "Unregistered semantic recipe")
    expected = dict(id=f"robotwin.{task}.randomized.script.v1", provider=PROVIDER,
                    benchmark_id="robotwin", backend_id="sapien", robot_id="aloha-agilex", method="SCRIPT_PLANNER",
                    control_mode=modes[recipe["release"]], sampling_preset="randomized",
                    robotwin_task_config="randomized")
    require(task in ROLES and all(recipe.get(k) == v for k, v in expected.items()), "Unregistered semantic recipe")
    require(recipe.get("execution") == execution, "Recipe execution differs from spec")
    identity = recipe_identity({k: v for k, v in recipe.items() if k not in DISPLAY_FIELDS}, execution)
    require(recipe.get("identity_sha256") == identity, "Recipe identity differs")
    require(request.get("recipe_id") == recipe["id"] and request.get("source_dataset_id") is None,
            "Request recipe/source differs")
    require(request.get("split") in {"TRAIN", "DEV", "TEST"}, "Invalid split")
    target = integer(request.get("target_episodes"), "target_episodes", 1)
    require(target <= integer(request.get("max_candidates"), "max_candidates", 1), "Candidate budget below target")
    integer(request.get("max_steps"), "max_steps", 1)
    integer(request.get("max_bytes"), "max_bytes", 1)
    integer(request.get("seed"), "master seed")
    require(execution.get("versions", {}).get("numpy") == "1.26.4" and
            execution.get("versions", {}).get("sapien") == "3.0.0b1", "Unreviewed native numeric semantics")
    for value in (execution.get("code_sha256"), spec.get("worker_code_sha256")):
        require(isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value),
                "Missing implementation identity")
    return recipe, request, execution


def numeric_snapshot(value, shape, name):
    require(isinstance(value, list) and len(shape) == 1 and len(value) == shape[0] and
            all(type(v) in (int, float) for v in value), "Invalid endpoint " + name + " scalar type")
    raw = np.asarray(value)
    require(raw.shape == shape and raw.dtype.kind in "fiu" and np.isfinite(raw).all(), "Invalid endpoint " + name)
    return raw.astype(np.float64)


def audit_episode(meta, arrays, spec):
    """Pure saved-array check; current-file and validator bindings are in audit()."""
    from local_platform.data_assets.dataset import validate_arrays

    recipe, request, execution = validate_spec(spec)
    require(meta.get("sha256") == digest({k: v for k, v in meta.items() if k != "sha256"}), "Episode checksum differs")
    data, steps, uncompressed = validate_arrays(arrays, profile=meta.get("profile"))
    require(meta.get("schema_version") == "local-generation-episode.v1" and type(meta.get("T")) is int and
            meta["T"] == steps <= request["max_steps"], "Episode transition count differs")
    require(meta.get("uncompressed_bytes") == uncompressed and meta.get("arrays") ==
            {k: {"shape": list(v.shape), "dtype": str(v.dtype)} for k, v in data.items()}, "Declared arrays differ")
    require(meta.get("task_id") == recipe["task_id"] and meta.get("split") == request["split"], "Episode task/split differs")
    provenance, profile, quality = meta["provenance"], meta["profile"], meta["quality"]
    expected = dict(provider=PROVIDER, generation_spec_sha256=spec["sha256"], recipe_id=recipe["id"],
                    generator_release=recipe["release"], sampling_preset="randomized", candidate_id=meta["candidate_id"])
    require(all(provenance.get(k) == v for k, v in expected.items()), "Episode provenance differs")
    index = integer(provenance.get("candidate_index"), "candidate_index")
    require(index < request["max_candidates"] and meta["candidate_id"] == f"candidate-{index:06d}" and
            type(provenance.get("seed")) is int and provenance["seed"] == seed_for(request["seed"], index),
            "Candidate/seed binding differs")
    source = provenance.get("source", {})
    require(source.get("revision") == execution.get("source_commit") and
            source.get("source_path") == execution.get("source_path") and
            source.get("assets") == execution.get("asset_identity") and source.get("tracked_source_clean") is True,
            "Episode native source binding differs")
    require(all(quality.get(k) is True for k in ("accepted", "complete_episode", "finite", "native_success")) and
            quality.get("initial_state_success") is False and type(quality.get("steps")) is int and
            quality["steps"] == steps, "Episode quality differs")
    require(all(profile.get(k) == recipe[k] for k in ("benchmark_id", "backend_id", "robot_id", "control_mode")) and
            profile.get("semantic_schema") == SCHEMA, "Semantic profile differs")
    require(data["terminated"][-1] and not data["terminated"][:-1].any() and not data["truncated"].any(),
            "Terminal flags differ")

    poses, cache = data["state__actor_pose_wxyz"], data["state__gripper_command_cache"]
    require(poses.dtype == np.float32 and poses.ndim == 3 and poses.shape[0] == steps + 1 and poses.shape[2] == 7,
            "Actor pose precision/shape differs")
    require(cache.dtype == np.float64 and cache.shape == (steps + 1, 2) and np.all((cache >= 0) & (cache <= 1)),
            "Gripper cache must be float64 T+1 by 2 in [0,1]")
    two_stage = recipe["release"] == "2.0.0"
    order = ([f"{i}:{name}" for i, name in enumerate(provenance["actor_order"])]
             if two_stage else profile.get("state_actor_order"))
    require(isinstance(order, list) and len(order) == poses.shape[1] and
            all(isinstance(v, str) and v.startswith(f"{i}:") and len(v) > len(f"{i}:") for i, v in enumerate(order)),
            "Invalid canonical actor slots")
    roles, bindings = ((provenance.get("semantic_objects"), provenance.get("semantic_roles")) if two_stage
                       else (profile.get("semantic_objects"), profile.get("semantic_object_bindings")))
    expected_roles = ROLES[recipe["task_id"]]
    require(isinstance(roles, dict) and set(roles) == expected_roles and isinstance(bindings, dict) and
            set(bindings) == expected_roles, "Semantic role keys differ")
    for role, slot in roles.items():
        require(type(slot) is int and 0 <= slot < poses.shape[1], "Invalid semantic role index")
        binding = bindings[role]
        require(isinstance(binding, dict) and set(binding) == {"attribute", "actor_name", "model_id"}, "Invalid role binding fields")
        name, model = binding["actor_name"], binding["model_id"]
        require(binding["attribute"] == role + ".actor" and name in MODELS[role] and
                type(model) is int and model in MODELS[role][name] and order[slot] == f"{slot}:{name}",
                "Native role/model binding differs")
    require(len(set(roles.values())) == len(roles), "Semantic roles share one actor")

    if two_stage:
        indices = data["state__physics_step"]
        require(profile.get("timing_mode") == "robotwin_official_capture" and
                indices.dtype == np.int64 and indices.shape == (steps + 1,) and
                indices[0] >= 0 and np.all(np.diff(indices) >= 0), "Official capture clock differs")
        physics = int(indices[-1] - indices[0])
        frequency = NATIVE_PHYSICS_FREQUENCY_HZ
        endpoints = {stage: provenance.get(stage + "_endpoint") for stage in ("initial", "final")}
    else:
        mask = data["command__valid_substeps"]
        require(mask.dtype == np.bool_ and mask.shape == (steps, 15), "Dense prefix shape differs")
        counts = mask.sum(axis=1)
        require(np.all(counts > 0) and np.all(mask == (np.arange(15) < counts[:, None])) and np.all(counts[:-1] == 15),
                "Invalid dense command prefix")
        indices = np.r_[0, np.cumsum(counts)]
        physics = int(indices[-1])
        require(type(quality.get("physics_steps")) is int and quality["physics_steps"] == physics, "Physics count differs")
        frequency = profile.get("physics_frequency_hz")
        require(type(frequency) in (int, float) and frequency == NATIVE_PHYSICS_FREQUENCY_HZ,
                "Invalid fixed native physics frequency")
        endpoints = profile.get("predicate_endpoints")
    captured_times = np.asarray([round(int(n) * NATIVE_TIMESTEP_SECONDS * 1_000_000_000) for n in indices], dtype=np.int64)
    require(np.array_equal(data["sim_time_ns"], captured_times - captured_times[0]), "Physics clock differs")
    require(isinstance(endpoints, dict) and set(endpoints) == {"initial", "final"}, "Missing predicate endpoints")
    result = {}
    for stage, frame in (("initial", 0), ("final", steps)):
        endpoint = endpoints[stage]
        require(isinstance(endpoint, dict) and set(endpoint) ==
                {"frame_index", "sim_time_ns", "native_success", "gripper_command_cache", "object_pose_wxyz"},
                "Invalid endpoint fields")
        require(type(endpoint["frame_index"]) is int and endpoint["frame_index"] == frame and
                type(endpoint["sim_time_ns"]) is int and endpoint["sim_time_ns"] == int(data["sim_time_ns"][frame]),
                "Endpoint frame/clock differs")
        require(np.array_equal(numeric_snapshot(endpoint["gripper_command_cache"], (2,), "cache"), cache[frame]),
                "Endpoint cache differs from array")
        recorded_poses = endpoint["object_pose_wxyz"]
        require(isinstance(recorded_poses, dict) and set(recorded_poses) == expected_roles, "Endpoint roles differ")
        for role, slot in roles.items():
            # Compare in float64: casting metadata to float32 would hide changed JSON values.
            require(np.array_equal(numeric_snapshot(recorded_poses[role], (7,), "pose"), poses[frame, slot].astype(np.float64)),
                    "Endpoint pose differs from array")
        if recipe["task_id"] == "move_playingcard_away":
            # Native NumPy 1.26 scalar comparison widens this binary32 scalar.
            value = float(np.abs(poses[frame, roles["playingcards"], 0]))
            geometric = value > .23
            margins = [value - .23]
        else:
            delta = np.abs(poses[frame, roles["container"], :3] - poses[frame, roles["plate"], :3])
            epsilon = np.asarray([.05, .05, .03], dtype=np.float64)
            geometric = bool(np.all(delta.astype(np.float64) < epsilon))
            margins = (epsilon - delta.astype(np.float64)).tolist()
        opened = (cache[frame] > np.float64(.8)).tolist()
        success = bool(geometric and all(opened))
        require(type(endpoint["native_success"]) is bool and endpoint["native_success"] == success,
                "Saved native predicate differs from independent formula")
        require(success is (stage == "final"), "Initial must be false and final true")
        result[stage] = dict(frame_index=frame, sim_time_ns=int(data["sim_time_ns"][frame]), native_success=success,
                             geometric=bool(geometric), geometric_margins_m=margins, grippers_open=opened,
                             gripper_command_cache=cache[frame].tolist())
    family = meta.get("source_family_id")
    require(isinstance(family, str) and family.startswith("family-") and len(family) > 7, "Missing source family")
    canonical_family = "family-" + digest(dict(recipe_id=recipe["id"], release=recipe["release"],
                                              task_id=recipe["task_id"], seed=provenance["seed"]))
    return dict(candidate_id=meta["candidate_id"], candidate_index=index, seed=provenance["seed"],
                episode_sha256=meta["sha256"], array_sha256=meta["array_sha256"], source_family_id=family,
                canonical_source_family_id=canonical_family, uses_family_alias=family != canonical_family,
                steps=steps, physics_steps=physics, physics_frequency_hz=frequency,
                semantic_objects=roles, semantic_object_bindings=bindings,
                endpoints=result)


def check_current_execution(execution):
    """Only file identities and read-only native Git status; no runtime imports."""
    from local_platform.generation.provider_registry import code_identity
    from local_platform.native.content import file_digest
    from local_platform.generation.worker import code_identity as worker_identity
    from local_platform.runners.robotwin import source_identity

    require(code_identity(PROVIDER, ROOT) == execution["code_sha256"], "Current selected provider differs")
    source = source_identity(execution["source_path"])
    require(source["revision"] == execution["source_commit"] and source["assets"] == execution["asset_identity"],
            "Current native source differs")
    source_root = Path(source["source_path"])
    files = ["envs/" + task + ".py" for task in sorted(ROLES)]
    files += ["envs/robot/robot.py", "envs/_base_task.py", "envs/utils/actor_utils.py"]
    return dict(native_source=source, current_worker_code_sha256=worker_identity(),
                predicate_source_files={name: file_digest(source_root / name) for name in files})


def audit(directory, spec_path, validation_report_path):
    from local_platform.data_assets.dataset import read_episode, read_json, read_manifest
    from local_platform.native.content import file_digest, safe_path

    started = time.monotonic()
    directory, spec_path, validation_report_path = map(Path, (directory, spec_path, validation_report_path))
    spec, report = read_json(spec_path), read_json(validation_report_path)
    recipe, request, execution = validate_spec(spec)
    spec_file_sha, report_file_sha = file_digest(spec_path), file_digest(validation_report_path)
    manifest = read_manifest(directory)
    manifest_file_sha = file_digest(directory / "manifest.json")
    count = request["target_episodes"]
    job = spec.get("runtime_job_id")
    require(isinstance(job, str) and job.startswith("gen-"), "Worker spec must bind its actual generation job")
    expected = dict(id="dataset-" + job, generation_id=job, lineage_id=job, parent_dataset_id=None,
                    source_dataset_id=None, status="READY", recipe_id=recipe["id"], task_id=recipe["task_id"],
                    split=request["split"], target_episodes=count, accepted_episodes=count, plan_sha256=spec["sha256"],
                    execution=execution, quality_origin="native_generation", format_verified=True, native_success_verified=True)
    require(all(k in manifest and manifest[k] == v and (type(manifest[k]) is bool if type(v) is bool else True)
                for k, v in expected.items()), "Manifest/spec binding differs")
    expected_report = dict(schema_version="generation-capability-validation.v1", status="passed", job_status="succeeded",
                           stopped_reason="target_reached", recipe_id=recipe["id"], method=recipe["method"],
                           plan_id=spec["id"], plan_sha256=spec["sha256"], worker_code_sha256=spec["worker_code_sha256"],
                           identity_sha256=recipe["identity_sha256"], execution=execution, generation_id=job,
                           dataset_id=manifest["id"], dataset_sha256=manifest["sha256"], accepted_episodes=count)
    require(all(report.get(k) == v for k, v in expected_report.items()), "Validator report binding differs")
    for value in (manifest, report):
        for key in ("accepted_episodes", "attempted_candidates", "rejected_candidates"):
            integer(value.get(key), key)
    integer(manifest.get("target_episodes"), "manifest target", 1)
    current = check_current_execution(execution)
    candidates = report.get("candidate_results")
    require(isinstance(candidates, list) and count <= len(candidates) <= request["max_candidates"], "Invalid candidate ledger")
    accepted, seeds = {}, set()
    for index, candidate in enumerate(candidates):
        seed = seed_for(request["seed"], index)
        require(type(candidate.get("index")) is int and candidate["index"] == index and
                candidate.get("candidate_id") == f"candidate-{index:06d}" and type(candidate.get("seed")) is int and
                candidate["seed"] == seed and seed not in seeds and candidate.get("status") in {"accepted", "rejected"},
                "Candidate ledger identity/seed differs")
        seeds.add(seed)
        if candidate["status"] == "accepted":
            accepted[candidate["candidate_id"]] = candidate
    require(len(accepted) == count and len(manifest["episodes"]) == count, "Published/accepted count differs")
    require(all(value.get("attempted_candidates") == len(candidates) and
                value.get("rejected_candidates") == len(candidates) - count for value in (manifest, report)),
            "Candidate ledger totals differ")
    report_episodes = report.get("episodes")
    require(isinstance(report_episodes, list) and len(report_episodes) == count, "Validator episode list differs")
    by_id = {v["candidate_id"]: v for v in report_episodes}
    require(len(by_id) == count and set(by_id) == set(accepted), "Validator episode identities differ")
    rows, seen, paths, families, stored_bytes = [], set(), set(), set(), 0
    for entry in manifest["episodes"]:
        path = entry["path"]
        require(path not in paths, "Duplicate episode path")
        paths.add(path)
        meta, arrays = read_episode(directory, path)
        row = audit_episode(meta, arrays, spec)
        cid = row["candidate_id"]
        require(cid not in seen and cid in accepted and row["source_family_id"] not in families, "Duplicate or foreign episode/family")
        seen.add(cid); families.add(row["source_family_id"])
        require(all(entry.get(k) == meta[k] for k in ("candidate_id", "sha256", "T", "source_family_id", "split")),
                "Manifest episode entry differs")
        candidate, validator = accepted[cid], by_id[cid]
        require(path == candidate.get("episode_path") == f"episodes/{cid}.json" and candidate.get("steps") == meta["T"] and
                candidate.get("quality") == meta["quality"], "Accepted candidate binding differs")
        require(validator.get("episode_sha256") == meta["sha256"] and validator.get("steps") == meta["T"] and
                validator.get("observation_frames") == meta["T"] + 1 and validator.get("native_success") is True and
                validator.get("source_family_id") == meta["source_family_id"], "Validator episode binding differs")
        require(meta["provenance"]["source"] == current["native_source"], "Episode current source differs")
        metadata_path, array_path = safe_path(directory, path), safe_path(directory, meta["array_file"])
        require(meta["array_file"] == f"episodes/{cid}.npz", "Candidate array path differs")
        stored_bytes += metadata_path.stat().st_size + array_path.stat().st_size
        row.update(metadata_file_sha256=file_digest(metadata_path), metadata_path=path, array_path=meta["array_file"])
        rows.append(row)
    require(seen == set(accepted) and stored_bytes == manifest["size_bytes"] <= request["max_bytes"], "Dataset bytes or coverage differs")
    commands = sum(row["steps"] for row in rows)
    require(report.get("commands") == commands == report.get("training_reader_transitions"), "Validator transition count differs")
    require(check_current_execution(execution) == current and file_digest(spec_path) == spec_file_sha and
            file_digest(validation_report_path) == report_file_sha and file_digest(directory / "manifest.json") == manifest_file_sha,
            "Audit inputs changed during readback")
    return dict(schema_version="robotwin-semantic-roles-audit.v1", status="passed", scope=SCOPE,
                dataset=str(directory.resolve()), dataset_sha256=manifest["sha256"], manifest_file_sha256=manifest_file_sha,
                spec=str(spec_path.resolve()), spec_sha256=spec["sha256"], spec_file_sha256=spec_file_sha,
                validation_report=str(validation_report_path.resolve()), validation_report_sha256=report_file_sha,
                recipe_id=recipe["id"], identity_sha256=recipe["identity_sha256"], provider=PROVIDER,
                provider_code_sha256=execution["code_sha256"], worker_code_sha256=spec["worker_code_sha256"],
                current_worker_matches_execution=current["current_worker_code_sha256"] == spec["worker_code_sha256"],
                **current, accepted_episodes=count, attempted_candidates=len(candidates), commands=commands,
                physics_steps=sum(row["physics_steps"] for row in rows), episodes=rows,
                script_sha256=file_digest(__file__), seconds=time.monotonic() - started)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--validation-report", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("Output already exists; preserve previous evidence")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    try:
        result = audit(args.dataset, args.spec, args.validation_report)
    except Exception as exc:
        result = dict(schema_version="robotwin-semantic-roles-audit.v1", status="failed", scope=SCOPE,
                      error_type=type(exc).__name__, error=str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        json.dump(result, stream, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    print(json.dumps({"status": result["status"], "output": str(args.output)}, ensure_ascii=False))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
