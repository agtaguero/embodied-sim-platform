"""Independent saved-state checks; fixtures never launch a native runtime."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from local_platform.data_assets.dataset import atomic_json, publish_dataset, read_episode, write_episode
from local_platform.native.content import digest
from scripts.validation import audit_robotwin_semantic_roles as audit


def spec_for(task="place_container_plate", release="1.1.0"):
    execution = dict(code_sha256="a" * 64, source_commit="e" * 40, source_path="/fixed/robotwin-source",
                     asset_identity={"revision": "f" * 40}, versions={"numpy": "1.26.4", "sapien": "3.0.0b1"})
    recipe = dict(id=f"robotwin.{task}.randomized.script.v1", task_id=task, provider=audit.PROVIDER,
                  release=release, benchmark_id="robotwin", backend_id="sapien", robot_id="aloha-agilex",
                  method="SCRIPT_PLANNER", control_mode=("xpolicylab_next_frame" if release == "2.0.0"
                                                       else "native_dense_joint_position_velocity"),
                  sampling_preset="randomized", robotwin_task_config="randomized", name="fixture")
    identity = digest({"recipe": recipe, "execution": execution})
    recipe.update(execution=execution, identity_sha256=identity, available=True, reason="",
                  validation_status="dependencies_checked", validation_evidence=None)
    spec = dict(schema_version="generation-plan.v1", id="gplan-fixture", status="READY", reasons=[],
                recipe=recipe, execution=execution, worker_code_sha256="b" * 64,
                request=dict(recipe_id=recipe["id"], seed=37, target_episodes=1, max_candidates=3,
                             max_steps=30, max_bytes=1_000_000, source_dataset_id=None, split="TRAIN"))
    spec["sha256"] = digest(spec)
    spec.update(runtime_job_id="gen-fixture", resume={"completed_indices": [], "accepted_episodes": 0})
    return spec


def source_for(spec):
    ex = spec["execution"]
    return dict(source_path=ex["source_path"], revision=ex["source_commit"],
                assets=ex["asset_identity"], tracked_source_clean=True)


def refresh(meta, arrays):
    """Seal a stored fixture and its direct endpoint values, not its predicate."""
    for stage, frame in (("initial", 0), ("final", 2)):
        meta["profile"]["predicate_endpoints"][stage] = dict(
            frame_index=frame, sim_time_ns=int(arrays["sim_time_ns"][frame]), native_success=stage == "final",
            gripper_command_cache=arrays["state__gripper_command_cache"][frame].tolist(),
            object_pose_wxyz={role: arrays["state__actor_pose_wxyz"][frame, index].tolist()
                             for role, index in meta["profile"]["semantic_objects"].items()})
    meta["arrays"] = {key: {"shape": list(value.shape), "dtype": str(value.dtype)} for key, value in arrays.items()}
    meta["uncompressed_bytes"] = sum(value.nbytes for value in arrays.values())
    reseal(meta)


def reseal(meta):
    meta["sha256"] = digest({k: v for k, v in meta.items() if k != "sha256"})


def episode(task="place_container_plate"):
    spec = spec_for(task)
    # Opposite-category clutter and duplicate unrelated names are deliberately
    # present. The task actor is not index zero or the first matching category.
    names = ["021_cup", "chip_can", "chip_can", "003_plate", "002_bowl"]
    roles = {"container": 4, "plate": 3}
    bindings = {"container": dict(attribute="container.actor", actor_name="002_bowl", model_id=3),
                "plate": dict(attribute="plate.actor", actor_name="003_plate", model_id=0)}
    if task == "move_playingcard_away":
        names[4] = "081_playingcards"
        roles = {"playingcards": 4}
        bindings = {"playingcards": dict(attribute="playingcards.actor", actor_name="081_playingcards", model_id=2)}
    poses = np.zeros((3, 5, 7), np.float32)
    poses[:, :, 3] = 1
    poses[:, :, 2] = .75
    poses[0, 4, 0] = .1
    poses[1, 4, 0] = .15
    poses[2, 4, 0] = .3 if task == "move_playingcard_away" else .01
    mask = np.ones((2, 15), bool)
    mask[1, 2:] = False
    arrays = {"state__actor_pose_wxyz": poses, "state__gripper_command_cache": np.ones((3, 2), np.float64),
              "obs__rgb": np.zeros((3, 2, 2, 3), np.uint8), "command__valid_substeps": mask,
              "command__joint_drive_position": np.zeros((2, 15, 2), np.float32),
              "rewards": np.zeros(2, np.float32), "terminated": np.array([False, True]),
              "truncated": np.zeros(2, bool), "sim_time_ns": np.array([0, 60_000_003, 68_000_003], np.int64)}
    seed = int.from_bytes(hashlib.sha256(b"native-generation-v1:37:0").digest()[:4], "big")
    family = "family-" + digest(dict(recipe_id=spec["recipe"]["id"], release="1.1.0", task_id=task, seed=seed))
    meta = dict(schema_version="local-generation-episode.v1", candidate_id="candidate-000000", task_id=task,
                T=2, split="TRAIN", source_family_id=family, array_sha256="c" * 64,
                quality=dict(accepted=True, complete_episode=True, finite=True, native_success=True,
                             initial_state_success=False, steps=2, physics_steps=17),
                provenance=dict(provider=audit.PROVIDER, generation_spec_sha256=spec["sha256"],
                                recipe_id=spec["recipe"]["id"], generator_release="1.1.0", sampling_preset="randomized",
                                source=source_for(spec), candidate_id="candidate-000000", candidate_index=0, seed=seed),
                profile=dict(benchmark_id="robotwin", backend_id="sapien", robot_id="aloha-agilex",
                             control_mode="native_dense_joint_position_velocity", semantic_schema=audit.SCHEMA,
                             semantic_objects=roles, semantic_object_bindings=bindings,
                             state_actor_order=[f"{i}:{name}" for i, name in enumerate(names)],
                             physics_frequency_hz=249.99998812563774, predicate_endpoints={}))
    refresh(meta, arrays)
    return meta, arrays, spec


@pytest.mark.parametrize("task", sorted(audit.ROLES))
def test_independent_formula_uses_bound_role_not_name_or_order(task):
    meta, arrays, spec = episode(task)
    result = audit.audit_episode(meta, arrays, spec)
    assert result["endpoints"]["initial"]["native_success"] is False
    assert result["endpoints"]["final"]["native_success"] is True
    assert result["physics_steps"] == 17
    assert not result["uses_family_alias"]
    # Geometry or motion quality of the constant fixture images is deliberately
    # outside this auditor's claim; the native validator owns RGB verification.


def test_native_binary32_timestep_and_recorded_frequency_are_exact():
    # Literal actual native readback, independent of auditor constants. The
    # task requests .004, while get_timestep() returns this widened binary32.
    timestep = 0.004000000189989805
    assert float(np.float32(1 / 250)) == timestep
    assert audit.NATIVE_TIMESTEP_SECONDS == timestep
    assert audit.NATIVE_PHYSICS_FREQUENCY_HZ == 249.99998812563774
    meta, arrays, spec = episode()
    result = audit.audit_episode(meta, arrays, spec)
    assert result["physics_frequency_hz"] == 1 / timestep
    assert result["endpoints"]["final"]["sim_time_ns"] == round(17 * timestep * 1_000_000_000)


def test_two_stage_semantic_audit_uses_native_capture_indices_and_episode_roles():
    meta, arrays, _ = episode()
    spec = spec_for(release="2.0.0")
    profile, provenance = meta["profile"], meta["provenance"]
    profile.update(control_mode="xpolicylab_next_frame", timing_mode="robotwin_official_capture")
    arrays.pop("command__valid_substeps")
    arrays["command__right_ee_joint_states"] = np.ones((2, 1), np.float32)
    arrays["state__physics_step"] = np.array([0, 15, 15], dtype=np.int64)
    arrays["sim_time_ns"][-1] = arrays["sim_time_ns"][1]
    refresh(meta, arrays)
    endpoints = profile.pop("predicate_endpoints")
    provenance.update(generator_release="2.0.0", generation_spec_sha256=spec["sha256"],
                      actor_order=[slot.split(":", 1)[1] for slot in profile.pop("state_actor_order")],
                      semantic_roles=profile.pop("semantic_object_bindings"), semantic_objects=profile.pop("semantic_objects"),
                      initial_endpoint=endpoints["initial"], final_endpoint=endpoints["final"])
    reseal(meta)
    assert audit.audit_episode(meta, arrays, spec)["physics_steps"] == 15


@pytest.mark.parametrize("frequency", [250., 249.9, 0., True,
    float(np.nextafter(249.99998812563774, 0.)),
    float(np.nextafter(249.99998812563774, float("inf")))])
def test_physics_frequency_rejects_even_one_ulp_or_idealized_rate(frequency):
    meta, arrays, spec = episode()
    meta["profile"]["physics_frequency_hz"] = frequency
    reseal(meta)
    with pytest.raises(ValueError, match="physics frequency"):
        audit.audit_episode(meta, arrays, spec)


@pytest.mark.parametrize("frequency", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_frequency_cannot_enter_canonical_episode(frequency):
    meta, arrays, spec = episode()
    meta["profile"]["physics_frequency_hz"] = frequency
    with pytest.raises(ValueError, match="JSON compliant"):
        audit.audit_episode(meta, arrays, spec)


@pytest.mark.parametrize("times", [[0, 60_000_000, 68_000_000],
                                  [0, 60_000_002, 68_000_003],
                                  [0, 60_000_003, 68_000_004]])
def test_exact_native_clock_rejects_idealized_or_one_ns_mutations(times):
    meta, arrays, spec = episode()
    arrays["sim_time_ns"] = np.asarray(times, np.int64)
    refresh(meta, arrays)  # Reseal endpoints too: checksum mismatch is not the test.
    with pytest.raises(ValueError, match="Physics clock"):
        audit.audit_episode(meta, arrays, spec)


@pytest.mark.parametrize("slot", [True, -1, 5, 4.0, "4"])
def test_role_index_must_be_nonboolean_bounded_integer(slot):
    meta, arrays, spec = episode()
    meta["profile"]["semantic_objects"]["container"] = slot
    reseal(meta)
    with pytest.raises(ValueError, match="role index"):
        audit.audit_episode(meta, arrays, spec)


@pytest.mark.parametrize("mutation", ["missing", "extra", "attribute", "name", "model", "model_bool", "slot", "order", "schema"])
def test_role_binding_tampering_is_rejected(mutation):
    meta, arrays, spec = episode()
    p = meta["profile"]
    if mutation == "missing":
        p["semantic_objects"].pop("plate")
    elif mutation == "extra":
        p["semantic_objects"]["distractor"] = 0
    elif mutation == "attribute":
        p["semantic_object_bindings"]["container"]["attribute"] = "plate.actor"
    elif mutation == "name":
        p["semantic_object_bindings"]["container"]["actor_name"] = "021_cup"
    elif mutation == "model":
        p["semantic_object_bindings"]["container"]["model_id"] = 4
    elif mutation == "model_bool":
        p["semantic_object_bindings"]["plate"]["model_id"] = False
    elif mutation == "slot":
        p["semantic_objects"]["container"] = 0
    elif mutation == "order":
        p["state_actor_order"][4] = "0:002_bowl"
    else:
        p["semantic_schema"] = "future.v2"
    reseal(meta)
    with pytest.raises(ValueError):
        audit.audit_episode(meta, arrays, spec)


@pytest.mark.parametrize("field,dtype", [("state__gripper_command_cache", np.float32), ("state__actor_pose_wxyz", np.float64)])
def test_recorded_precision_cannot_be_changed(field, dtype):
    meta, arrays, spec = episode()
    arrays[field] = arrays[field].astype(dtype)
    refresh(meta, arrays)
    with pytest.raises(ValueError, match="precision|float64"):
        audit.audit_episode(meta, arrays, spec)


def test_cache_threshold_uses_exact_binary64_not_float32_rounding():
    meta, arrays, spec = episode()
    arrays["state__gripper_command_cache"][-1] = np.nextafter(.8, 1.)
    refresh(meta, arrays)
    assert audit.audit_episode(meta, arrays, spec)["endpoints"]["final"]["grippers_open"] == [True, True]
    arrays["state__gripper_command_cache"][-1, 0] = .8
    refresh(meta, arrays)
    with pytest.raises(ValueError, match="predicate"):
        audit.audit_episode(meta, arrays, spec)


def test_cards_native_scalar_threshold_is_not_rounded_to_float32():
    meta, arrays, spec = episode("move_playingcard_away")
    arrays["state__actor_pose_wxyz"][-1, 4, 0] = np.float32(.23)
    refresh(meta, arrays)
    assert float(np.float32(.23)) > .23
    assert audit.audit_episode(meta, arrays, spec)["endpoints"]["final"]["native_success"]
    arrays["state__actor_pose_wxyz"][-1, 4, 0] = np.nextafter(np.float32(.23), np.float32(0))
    refresh(meta, arrays)
    with pytest.raises(ValueError, match="predicate"):
        audit.audit_episode(meta, arrays, spec)


def test_plate_keeps_native_float32_subtraction_before_float64_threshold():
    meta, arrays, spec = episode()
    arrays["state__actor_pose_wxyz"][-1, 4, 0] = np.float32(.05)
    arrays["state__actor_pose_wxyz"][-1, 3, 0] = np.float32(2 ** -30)
    # Subtracting after widening would incorrectly accept this point.
    assert float(arrays["state__actor_pose_wxyz"][-1, 4, 0]) - 2 ** -30 < .05
    refresh(meta, arrays)
    with pytest.raises(ValueError, match="predicate"):
        audit.audit_episode(meta, arrays, spec)


@pytest.mark.parametrize("mutation", ["cache", "cache_bool", "pose_bool", "pose_sub_float32", "time", "frame_bool", "native_flag", "role", "nan"])
def test_endpoint_equality_is_exact_without_casting_away_differences(mutation):
    meta, arrays, spec = episode()
    end = meta["profile"]["predicate_endpoints"]["final"]
    if mutation == "cache":
        end["gripper_command_cache"][0] = .999999
    elif mutation == "cache_bool":
        end["gripper_command_cache"][0] = True
    elif mutation == "pose_bool":
        end["object_pose_wxyz"]["container"][3] = True
    elif mutation == "pose_sub_float32":
        end["object_pose_wxyz"]["container"][0] += 1e-12
    elif mutation == "time":
        end["sim_time_ns"] += 1
    elif mutation == "frame_bool":
        end["frame_index"] = True
    elif mutation == "native_flag":
        end["native_success"] = 1
    elif mutation == "role":
        end["object_pose_wxyz"].pop("plate")
    else:
        arrays["state__gripper_command_cache"][1, 0] = np.nan
    reseal(meta)
    with pytest.raises(ValueError):
        audit.audit_episode(meta, arrays, spec)


@pytest.mark.parametrize("mutation", ["initial_success", "early_done", "truncated", "mask_hole", "clock", "seed", "provider", "source"])
def test_state_clock_and_provenance_fail_closed(mutation):
    meta, arrays, spec = episode()
    if mutation == "initial_success":
        arrays["state__actor_pose_wxyz"][0, 4, 0] = 0
    elif mutation == "early_done":
        arrays["terminated"][0] = True
    elif mutation == "truncated":
        arrays["truncated"][-1] = True
    elif mutation == "mask_hole":
        arrays["command__valid_substeps"][1, 1:3] = [False, True]
    elif mutation == "clock":
        arrays["sim_time_ns"][-1] += 1
    elif mutation == "seed":
        meta["provenance"]["seed"] += 1
    elif mutation == "provider":
        meta["provenance"]["provider"] = "robotwin_expert"
    else:
        meta["provenance"]["source"]["revision"] = "0" * 40
    refresh(meta, arrays)
    with pytest.raises(ValueError):
        audit.audit_episode(meta, arrays, spec)


def stored_fixture(tmp_path, monkeypatch):
    meta, arrays, spec = episode()
    raw = tmp_path / "raw"
    relative = write_episode(raw, meta["candidate_id"], arrays, meta)
    stored, _ = read_episode(raw, relative)
    manifest = dict(id="dataset-gen-fixture", generation_id="gen-fixture", lineage_id="gen-fixture",
                    parent_dataset_id=None, source_dataset_id=None, status="READY", recipe_id=spec["recipe"]["id"],
                    task_id=meta["task_id"], split="TRAIN", target_episodes=1, plan_sha256=spec["sha256"],
                    execution=spec["execution"], quality_origin="native_generation", format_verified=True,
                    native_success_verified=True, attempted_candidates=1, rejected_candidates=0)
    manifest = publish_dataset(raw, tmp_path / "datasets", manifest, [relative])
    directory = tmp_path / "datasets" / manifest["id"]
    report = dict(schema_version="generation-capability-validation.v1", status="passed", job_status="succeeded",
                  stopped_reason="target_reached", recipe_id=spec["recipe"]["id"], method="SCRIPT_PLANNER",
                  plan_id=spec["id"], plan_sha256=spec["sha256"], worker_code_sha256=spec["worker_code_sha256"],
                  identity_sha256=spec["recipe"]["identity_sha256"], execution=spec["execution"], generation_id="gen-fixture",
                  dataset_id=manifest["id"], dataset_sha256=manifest["sha256"], accepted_episodes=1,
                  attempted_candidates=1, rejected_candidates=0, commands=2, training_reader_transitions=2,
                  candidate_results=[dict(candidate_id=meta["candidate_id"], index=0, seed=meta["provenance"]["seed"],
                                          status="accepted", episode_path=relative, steps=2, quality=meta["quality"])],
                  episodes=[dict(candidate_id=meta["candidate_id"], episode_sha256=stored["sha256"], steps=2,
                                 observation_frames=3, native_success=True, source_family_id=meta["source_family_id"])])
    spec_path, report_path = tmp_path / "spec.json", tmp_path / "validation.json"
    atomic_json(spec_path, spec); atomic_json(report_path, report)
    monkeypatch.setattr(audit, "check_current_execution", lambda ex: dict(native_source=source_for(spec),
                                                                        current_worker_code_sha256="d" * 64))
    return directory, spec_path, report_path


def test_full_reader_binds_validator_and_preserves_historical_worker(tmp_path, monkeypatch):
    args = stored_fixture(tmp_path, monkeypatch)
    result = audit.audit(*args)
    assert result["status"] == "passed" and result["accepted_episodes"] == 1
    assert result["worker_code_sha256"] == "b" * 64
    assert result["current_worker_code_sha256"] == "d" * 64
    assert result["current_worker_matches_execution"] is False


@pytest.mark.parametrize("mutation", ["validator_sha", "worker", "count_bool", "empty_ready", "duplicate", "entry_family", "foreign_plan", "coherent_endpoint"])
def test_storage_binding_and_original_validator_anchor(tmp_path, monkeypatch, mutation):
    directory, sp, rp = stored_fixture(tmp_path, monkeypatch)
    report = json.loads(rp.read_text())
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if mutation == "validator_sha":
        report["dataset_sha256"] = "0" * 64
    elif mutation == "worker":
        report["worker_code_sha256"] = "0" * 64
    elif mutation == "count_bool":
        report["accepted_episodes"] = True
    elif mutation == "empty_ready":
        manifest.update(episodes=[], accepted_episodes=0)
    elif mutation == "duplicate":
        manifest["episodes"].append(copy.deepcopy(manifest["episodes"][0]))
        manifest["accepted_episodes"] = 2
    elif mutation == "entry_family":
        manifest["episodes"][0]["source_family_id"] = "family-changed"
    elif mutation == "foreign_plan":
        spec = json.loads(sp.read_text()); spec["request"]["seed"] = 99
        atomic_json(sp, spec)
    else:
        path = directory / manifest["episodes"][0]["path"]
        meta = json.loads(path.read_text())
        meta["profile"]["semantic_object_bindings"]["container"]["model_id"] = 2
        reseal(meta); atomic_json(path, meta)
        manifest["episodes"][0]["sha256"] = meta["sha256"]
    manifest["sha256"] = digest({k: v for k, v in manifest.items() if k != "sha256"})
    atomic_json(manifest_path, manifest); atomic_json(rp, report)
    with pytest.raises(ValueError):
        audit.audit(directory, sp, rp)


def test_current_selected_provider_is_not_replaced_by_global_worker_match(tmp_path, monkeypatch):
    args = stored_fixture(tmp_path, monkeypatch)
    def changed(execution):
        raise ValueError("Current selected provider differs")
    monkeypatch.setattr(audit, "check_current_execution", changed)
    with pytest.raises(ValueError, match="selected provider"):
        audit.audit(*args)


def test_current_source_hashes_actual_predicate_files_without_runtime(tmp_path, monkeypatch):
    from local_platform.generation import provider_registry, worker
    from local_platform.runners import robotwin
    ex = spec_for()["execution"]
    source = dict(source_path=str(tmp_path), revision=ex["source_commit"], assets=ex["asset_identity"])
    names = ["envs/move_playingcard_away.py", "envs/place_container_plate.py", "envs/robot/robot.py",
             "envs/_base_task.py", "envs/utils/actor_utils.py"]
    for name in names:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# " + name)
    monkeypatch.setattr(provider_registry, "code_identity", lambda *a: ex["code_sha256"])
    monkeypatch.setattr(worker, "code_identity", lambda: "d" * 64)
    monkeypatch.setattr(robotwin, "source_identity", lambda *a: source)
    before = audit.check_current_execution(ex)
    assert before["predicate_source_files"] == {
        name: hashlib.sha256(("# " + name).encode()).hexdigest() for name in names}
    (tmp_path / names[0]).write_text("# changed")
    assert before != audit.check_current_execution(ex)


def test_cli_writes_new_report_and_never_overwrites(tmp_path, monkeypatch):
    directory, spec, validation = stored_fixture(tmp_path, monkeypatch)
    output = tmp_path / "audit.json"
    argv = ["--dataset", str(directory), "--spec", str(spec), "--validation-report", str(validation), "--output", str(output)]
    assert audit.main(argv) == 0
    saved = output.read_bytes()
    with pytest.raises(SystemExit):
        audit.main(argv)
    assert output.read_bytes() == saved


def test_import_does_not_load_producer_runtime_or_catalog():
    root = Path(__file__).resolve().parents[2]
    code = """import sys
from scripts.validation import audit_robotwin_semantic_roles
assert not any(x in sys.modules for x in ('torch', 'sapien', 'mujoco',
    'local_platform.generation.catalog', 'local_platform.generation.native_robotwin_semantic'))
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
