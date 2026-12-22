"""Run inside the API Pod. Return only image pins from work still owned by the ledger."""

import json
import re


# Read the queue and its attempts together. Task payloads, container
# environments and worker credentials stay in PostgreSQL.
FROZEN = """
WITH pending AS (
    SELECT attempt_id FROM remote_attempts WHERE cleanup_complete=0 OR objects_cleaned=0
    UNION
    SELECT attempt_id FROM task_attempts WHERE NOT reclaimed
), frozen AS MATERIALIZED (
    SELECT spec::jsonb AS request, NULL::jsonb AS pod, false AS has_job, true AS verified
    FROM tasks WHERE status NOT IN ('SUCCEEDED','FAILED','CANCELLED','EXPIRED')
    UNION ALL
    SELECT envelope::jsonb, job_manifest::jsonb #> '{spec,template,spec}', job_manifest IS NOT NULL,
           CASE WHEN job_manifest IS NULL THEN job_manifest_sha256 IS NULL AND submitted_at IS NULL AND job_uid IS NULL
                ELSE job_manifest_sha256=encode(sha256(convert_to(job_manifest,'UTF8')), 'hex') END
    FROM remote_attempts JOIN pending USING(attempt_id)
)
SELECT DISTINCT request->'image_digest', request ? 'profile_snapshot', request->'profile_snapshot', request->'profile_sha256',
       has_job, verified AND NOT coalesce(pod ? 'ephemeralContainers', false),
       ARRAY(SELECT item->>'image' FROM jsonb_array_elements(pod->'containers') AS item),
       ARRAY(SELECT item->>'image' FROM jsonb_array_elements(pod->'initContainers') AS item)
FROM frozen
"""


def images(rows):
    from local_platform.cluster_execution.configuration import ClusterProfile
    from local_platform.cluster_execution.profile_v2 import peer_role

    pins = set()
    for primary, has_profile, snapshot, digest, has_job, verified, containers, initializers in rows:
        workers = [primary]
        if has_profile:
            profile = ClusterProfile.from_dict(snapshot, frozen_snapshot=True)
            if not profile.policy or profile.image != primary or profile.sha256 != digest:
                raise ValueError("Invalid frozen task profile")
            topology = profile.policy["topology"]
            if topology != "single-worker":
                workers.append(topology[peer_role(topology) + "_image"])
        # The staging image is selected when the controller freezes the Job.
        if not verified or (has_job and (containers != workers or len(initializers) != 1)):
            raise ValueError("Invalid frozen Job image bindings")
        for pin in workers + initializers:
            if not isinstance(pin, str) or not re.fullmatch(r"[^\s@]+@sha256:[a-f0-9]{64}", pin):
                raise ValueError("Invalid frozen task image")
            pins.add(pin)
    return sorted(pins)


def main():
    from local_platform.persistence.postgres import connect, credential_path, require_schema

    with connect(credential_path()) as db, db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        require_schema(db)
        pins = images(db.execute(FROZEN))
    print(json.dumps(pins))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Could not verify frozen task images") from None
