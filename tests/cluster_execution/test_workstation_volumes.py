"""Check the proposed static-volume layout and offline Kubernetes readbacks. No mounted data needed."""

from copy import deepcopy
from uuid import UUID

import pytest

from scripts.dev import workstation_volumes as volumes


CLAIMS = {
    "controller": ("system", "pilot-controller"),
    "postgres": ("data", "pilot-postgres"),
    "objects": ("data", "pilot-objects"),
}


@pytest.fixture
def layout():
    return {
        "schema": "sim-platform-workstation-storage.v1", "ephemeral": "fast",
        "volumes": {key: dict(uuid=str(UUID(int=i)), mount=root, stop="1Gi", warning="2Gi")
                    for i, (key, root) in enumerate((("fast", "/"), ("backup", "/cold")), start=1)},
        "growth": {key: dict(volume="backup" if key == "backup" else "fast", budget="8Gi")
                   for key in ("node", *CLAIMS, "backup")},
        "local_pilot": {"root": "/srv/example/volumes", "hostname": "worker-1", "storage_class": "pilot-local"},
    }


def _bound(plan):
    resources = deepcopy(plan["items"])
    claims = {}
    for index, doc in enumerate(resources):
        metadata = doc["metadata"]
        metadata["uid"] = str(UUID(int=10 + index))
        metadata["resourceVersion"] = "153"
        if doc["kind"] == "PersistentVolumeClaim":
            doc["status"] = {"phase": "Bound", "capacity": {"storage": "8192Mi"}}
            claims[doc["spec"]["volumeName"]] = metadata["uid"]
    for doc in resources:
        if doc["kind"] == "PersistentVolume":
            doc["spec"]["claimRef"].update(uid=claims[doc["metadata"]["name"]], kind="PersistentVolumeClaim")
            doc["status"] = {"phase": "Bound"}
    return resources


def test_plan_prebinds_dedicated_directories_and_pins_bound_objects(layout):
    result = volumes.review(layout, CLAIMS)
    assert result["binding_sha256"] is None
    plan = result["manifest"]
    assert plan["kind"] == "List" and len(plan["items"]) == 7
    sc, *pairs = plan["items"]
    assert sc["volumeBindingMode"] == "WaitForFirstConsumer" and sc["provisioner"] == "kubernetes.io/no-provisioner"
    for zone, pv, pvc in zip(sorted(CLAIMS), pairs[::2], pairs[1::2], strict=True):
        namespace, name = CLAIMS[zone]
        assert pv["spec"]["claimRef"] == {"namespace": namespace, "name": name}
        assert pv["spec"]["local"]["path"] == "/srv/example/volumes/" + zone
        assert pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
        assert pvc["spec"]["volumeName"] == pv["metadata"]["name"]
        assert pvc["spec"]["resources"]["requests"] == {"storage": "8Gi"}
        assert pvc["metadata"] == {"namespace": namespace, "name": name}
    rows = _bound(plan)
    pin = volumes.review(layout, CLAIMS, [dict(apiVersion="v1", kind="List", items=rows)])["binding_sha256"]
    assert len(pin) == 64
    for row in rows:
        row["metadata"]["resourceVersion"] = "156"
    assert volumes.review(layout, CLAIMS, rows[::-1], pin)["binding_sha256"] == pin
    # Kubernetes may create an entirely new PV with the same name and claim.
    rows[1]["metadata"]["uid"] = str(UUID(int=80))
    assert volumes.review(layout, CLAIMS, rows)["binding_sha256"] != pin
    with pytest.raises(ValueError):
        volumes.review(layout, CLAIMS, rows, pin)


@pytest.mark.parametrize("bad", ["/", ".", "/srv/x/..", "/cold/one", "relative", "//srv/local", "/srv//k"])
def test_require_dedicated_root_on_declared_primary(layout, bad):
    layout["local_pilot"]["root"] = bad
    with pytest.raises(ValueError):
        volumes.review(layout, CLAIMS)


@pytest.mark.parametrize("fault", [
    "class", "dynamic", "missing", "duplicate", "wrong-device", "unexpected-claim", "overlap", "host-path",
    "node", "reuse", "reclaim", "claim-ref", "pv-link", "request", "capacity", "read-only", "missing-uid",
    "deleting", "pending", "class-swap", "unbound", "copied-pvc", "block", "unverified",
])
def test_reject_inconsistent_readback(layout, fault):
    rows = _bound(volumes.review(layout, CLAIMS)["manifest"])
    sc, pv, pvc, other = rows[:4]
    spec = pv["spec"]
    claim = pvc["spec"]
    if fault == "class":
        sc["volumeBindingMode"] = "Immediate"
    elif fault == "dynamic":
        sc["provisioner"] = "rancher.io/local-path"
    elif fault == "missing":
        rows.pop()
    elif fault == "duplicate":
        rows.append(pvc)
    elif fault == "wrong-device":
        layout["growth"]["objects"]["volume"] = "backup"
    elif fault == "unexpected-claim":
        pvc["metadata"]["namespace"] = "jobs"
    elif fault == "overlap":
        spec["local"]["path"] = other["spec"]["local"]["path"]
    elif fault == "host-path":
        spec["hostPath"] = spec.pop("local")
    elif fault == "node":
        spec["nodeAffinity"]["required"]["nodeSelectorTerms"][0]["matchExpressions"][0]["values"].append("worker-2")
    elif fault == "reuse":
        pvc["metadata"]["uid"] = str(UUID(int=100))
    elif fault == "reclaim":
        spec["persistentVolumeReclaimPolicy"] = "Delete"
    elif fault == "claim-ref":
        spec["claimRef"]["namespace"] = "jobs"
    elif fault == "pv-link":
        claim["volumeName"] = other["metadata"]["name"]
    elif fault == "request":
        claim["resources"]["requests"]["storage"] = "9Gi"
    elif fault == "capacity":
        pvc["status"]["capacity"]["storage"] = "4Gi"
    elif fault == "read-only":
        spec["accessModes"] = ["ReadOnlyMany"]
    elif fault == "missing-uid":
        del sc["metadata"]["uid"]
    elif fault == "deleting":
        pv["metadata"]["deletionTimestamp"] = "2026-12-22T00:00:00Z"
    elif fault == "pending":
        pvc["status"]["phase"] = "Pending"
    elif fault == "class-swap":
        claim["storageClassName"] = "unrelated"
    elif fault == "unbound":
        rows = []
    elif fault == "copied-pvc":
        claim["dataSource"] = {"kind": "PersistentVolumeClaim", "name": "history"}
    elif fault == "block":
        spec["volumeMode"] = "Block"
    elif fault == "unverified":
        rows = None
    with pytest.raises(ValueError):
        volumes.review(layout, CLAIMS, rows, "1" * 64 if rows is None else None)
