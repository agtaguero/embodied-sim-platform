"""Check proposed worker profiles against live models, tasks and pool sizing inside the API Pod."""

import json
import os
from pathlib import Path
import sys


def check_pool(after, pool, tasks):
    """Drain affected work on the old sizing, then pause or size for the release or rollback target."""
    identities = {key: profile.sha256 for key, profile in after.profiles.items()}
    # Before migration 030 and until calibration, only whole-device profiles
    # can dispatch without an explicit digest. Paired time-slicing needs sizing.
    allowed = pool.get("gpu_profile_digests")
    for status, lane, key, digest, snapshot, sharing in tasks:
        if identities.get(key) == digest:
            continue
        # Legacy requests resolve the live profile again at dispatch and Pod observation.
        if not snapshot:
            raise ValueError(f"Drain {status} tasks depending on the original live profile {key}")
        # A v2 snapshot survives a config change, but sizing the target cannot
        # include an obsolete queued digest, even if dispatch is currently paused.
        if status == "QUEUED" and lane == "gpu" and (allowed is not None or sharing == "paired-time-slicing"):
            raise ValueError(f"Drain queued GPU tasks using the previous profile {key} before switching")

    if not allowed or not pool["active_capacity"]:
        return
    from local_platform.cluster_execution.gpu_placement import exclusive_gpu_slots

    # Sizing may intentionally exclude individual profiles that cannot fit a node.
    selected = {identities[key]: p for key, p in after.profiles.items() if p.gpu_class}
    for digest in allowed:
        profile = selected.get(digest)
        if profile is None:
            raise ValueError(f"Stale GPU pool digest {digest}. Pause dispatch or resize for the target profiles")
        if pool.get("gpu_node_bindings") is not None:
            from local_platform.cluster_execution.gpu_placement import validate_gpu_node_binding

            nodes = pool["gpu_node_bindings"].get(digest)
            validate_gpu_node_binding(profile, nodes)
            # Older APIs do not project the field. On schema 037 a NULL budget
            # on an already bound pool means it still needs re-calibration.
            if "gpu_node_slots" in pool:
                limits = pool["gpu_node_slots"]
                if not isinstance(limits, dict) or any(
                        type(limits.get(node)) is not int or limits[node] < 1
                        or (profile.gpu_class.paired_time_slicing and limits[node] != 1)
                        for node in nodes):
                    raise ValueError(f"Resize the GPU node budgets for {profile.id}")
        # This script also runs inside whole-device API releases (030–032),
        # where physical_gpu_slots is unavailable and all GPUs are exclusive.
        paired = profile.gpu_class.sharing == "paired-time-slicing"
        slots = 1 if paired or pool.get("serial_gpu", False) else exclusive_gpu_slots(profile)
        capacity = pool.get("paired_gpu_capacity" if paired else "exclusive_gpu_capacity")
        if ((paired and capacity is None) or slots > pool["active_capacity"]
                or (capacity is not None and slots > capacity)):
            raise ValueError(f"GPU pool capacity cannot dispatch {profile.id}. Resize for the target profiles")


def check(before, after, registrations, verified=None):
    verified = verified or {}
    selected = getattr(after, "release_model_qualifications", {})
    if set(verified) != set(selected):
        raise ValueError("Every selected release model needs its sealed qualification")
    protected, ready = set(), set()
    for identifier, state, key, saved_hash, image in registrations:
        previous, proposed = before.profiles.get(key), after.profiles.get(key)
        target_matches = bool(proposed and (proposed.sha256, proposed.image) == (saved_hash, image))
        if identifier in selected:
            target = after.profiles[selected[identifier]["profile_id"]]
            if state != "READY" or verified[identifier] != (target.id, target.sha256, target.image):
                raise ValueError(f"Model {identifier} has no enrolled qualification for its release target")
            ready.add(target.id)
        elif state == "READY" and target_matches:
            ready.add(key)
        prior_selection = getattr(before, "release_model_qualifications", {}).get(identifier)
        if prior_selection or previous and (previous.sha256, previous.image) == (saved_hash, image):
            if not target_matches and identifier not in verified:
                raise ValueError(f"Model {identifier} still depends on the enrolled identity of {key}")
            protected.add(identifier)
    if set(selected) - {row[0] for row in registrations}:
        raise ValueError("A released model is missing from the live registry")
    for route, key in after.routes.items():
        profile = after.profiles[key]
        if ("service.model_qualification" in profile.handlers and not route.startswith("model_validation")
                and (before.routes.get(route) != key or key not in before.profiles
                     or before.profiles[key].sha256 != profile.sha256) and key not in ready):
            raise ValueError(f"Route {route} needs a READY model qualified with the proposed profile {key}")
    return len(protected)


def verify_selected(config, models):
    from contextlib import ExitStack, closing
    from local_platform.app.public_dispatch import PublicDispatch
    from local_platform.cluster_execution.artifact_store.api import configured_artifacts
    from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
    from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase
    from local_platform.cluster_execution.service import ClusterService
    from local_platform.models.cluster_qualification import ClusterModelQualifications
    from local_platform.persistence.postgres import credential_path

    with ExitStack() as stack:
        store = stack.enter_context(closing(PostgresAttemptStore(Path(os.environ["SIM_PLATFORM_DATA"]),
            database=PostgresAttemptDatabase(credential_path(), None), startup_seconds=config.startup_seconds,
            lease_seconds=config.lease_seconds, exit_seconds=config.exit_seconds, finalize_seconds=config.finalize_seconds)))
        executor = PublicDispatch(store, config)
        executor.artifacts = configured_artifacts(store)
        stack.callback(executor.artifacts.objects.close)
        qualifications = ClusterModelQualifications(ClusterService(executor))
        verified = {}
        for model_id in config.release_model_qualifications:
            if model_id not in models or models[model_id]["status"] != "READY":
                raise ValueError("Release qualification needs a live READY model")
            row = qualifications.project_registered(models[model_id])
            verified[model_id] = (row["cluster_profile_id"], row["cluster_profile_sha256"], row["cluster_image_digest"])
        return verified


def main():
    from local_platform.cluster_execution.configuration import ClusterConfiguration
    from local_platform.persistence.postgres import connect, credential_path

    request = json.load(sys.stdin)
    before = ClusterConfiguration.from_dict(request.get("before") or json.loads(
        Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"]).read_bytes()))
    after = ClusterConfiguration.from_dict(request["after"])
    with connect(credential_path()) as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        # Read the deployed schema, including installations before the serial_gpu flag (032).
        pool = db.execute("SELECT to_jsonb(p) FROM execution_pools p WHERE id='gpu'").fetchone()
        if not pool:
            raise ValueError("Missing GPU pool configuration")
        tasks = db.execute("""SELECT DISTINCT status, pool_id, spec::jsonb->>'profile_id',
                                      profile_digest, spec::jsonb ? 'profile_snapshot',
                                      spec::jsonb #>> '{profile_snapshot,gpu_class,sharing}'
                               FROM tasks WHERE desired_state='RUN' AND
                                   (status IN ('STARTING','RUNNING') OR
                                    (status='QUEUED' AND queue_deadline_at>clock_timestamp()))""")
        check_pool(after, pool[0], tasks)
        rows = db.execute("""SELECT id, p->>'status', p->>'cluster_profile_id',
                                    p->>'cluster_profile_sha256', p->>'cluster_image_digest', p
                             FROM (SELECT id, payload::jsonb AS p FROM sim_models.models) AS m
                             WHERE p->>'status' IN ('READY','VALIDATING') AND p ? 'cluster_profile_id'""")
        registrations = list(rows)
    verified = verify_selected(after, {row[0]: row[5] for row in registrations}) if getattr(after, "release_model_qualifications", {}) else {}
    print(json.dumps({"protectedModels": check(before, after, [row[:5] for row in registrations], verified)}))


if __name__ == "__main__":
    main()
