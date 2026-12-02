"""Run in the deployed API image: check a proposed profile change against real model registrations."""

import json
import os
from pathlib import Path
import sys


def check(before, after, registrations):
    protected, ready = set(), set()
    for identifier, state, key, saved_hash, image in registrations:
        previous, proposed = before.profiles.get(key), after.profiles.get(key)
        if state == "READY" and proposed and (proposed.sha256, proposed.image) == (saved_hash, image):
            ready.add(key)
        if previous and (previous.sha256, previous.image) == (saved_hash, image):
            if not proposed or (proposed.sha256, proposed.image) != (saved_hash, image):
                raise ValueError(f"Model {identifier} still depends on the enrolled identity of {key}")
            protected.add(identifier)
    for route, key in after.routes.items():
        profile = after.profiles[key]
        if ("service.model_qualification" in profile.handlers and not route.startswith("model_validation")
                and (before.routes.get(route) != key or key not in before.profiles
                     or before.profiles[key].sha256 != profile.sha256) and key not in ready):
            raise ValueError(f"Route {route} needs a READY model qualified with the proposed profile {key}")
    return len(protected)


def main():
    from local_platform.cluster_execution.configuration import ClusterConfiguration
    from local_platform.persistence.postgres import connect, credential_path

    request = json.load(sys.stdin)
    before = ClusterConfiguration.from_dict(request.get("before") or json.loads(
        Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"]).read_bytes()))
    after = ClusterConfiguration.from_dict(request["after"])
    with connect(credential_path(), options="-c default_transaction_read_only=on") as db:
        rows = db.execute("""SELECT id, p->>'status', p->>'cluster_profile_id',
                             p->>'cluster_profile_sha256', p->>'cluster_image_digest'
                             FROM (SELECT id, payload::jsonb AS p FROM sim_models.models) AS m
                             WHERE p->>'status' IN ('READY','VALIDATING') AND p ? 'cluster_profile_id'""")
        print(json.dumps({"protectedModels": check(before, after, rows)}))


if __name__ == "__main__":
    main()
