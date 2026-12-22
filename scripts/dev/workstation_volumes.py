"""Plan three retained local volumes for the empty workstation and verify pinned offline readbacks.

No path is resolved or opened on the operator's machine. The target node must independently check
its actual directories and mount identity before first use and after a restart.
"""

from hashlib import sha256
import json
from pathlib import PurePosixPath
import re

from local_platform.cluster_execution.models import dns_label
from local_platform.migration.workstation_guard import Guard, quantity


def _require(ok):
    if not ok:
        raise ValueError("Unexpected workstation local volume or binding")


def _path(text):
    path = PurePosixPath(text)
    _require(path.anchor == "/" and path.as_posix() == text and ".." not in path.parts and "\0" not in text)
    return path


def _plan(layout, claims):
    Guard.from_layout(layout, heartbeat=60)
    _require(set(claims) == {"controller", "postgres", "objects"} and len(set(claims.values())) == 3)
    site = layout["local_pilot"]
    root = _path(site["root"])
    mounts = {key: _path(v["mount"]) for key, v in layout["volumes"].items()}
    primary = mounts[layout["ephemeral"]]
    _require(primary in root.parents)
    for key, other in mounts.items():
        if key != layout["ephemeral"]:
            _require(other != primary and other != root and root not in other.parents
                     and (other not in root.parents or other in primary.parents))
    name = dns_label(site["storage_class"])
    hostname = site["hostname"]
    _require(isinstance(hostname, str) and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,61}[A-Za-z0-9])?", hostname))
    documents = [dict(apiVersion="storage.k8s.io/v1", kind="StorageClass", metadata=dict(name=name),
                      provisioner="kubernetes.io/no-provisioner", reclaimPolicy="Retain",
                      volumeBindingMode="WaitForFirstConsumer")]
    match = dict(key="kubernetes.io/hostname", operator="In", values=[hostname])
    for zone, (namespace, claim) in sorted(claims.items()):
        storage = quantity(layout["growth"][zone]["budget"])
        _require(storage < 2**63)
        size = dict(storage=f"{storage // 2**30}Gi" if storage % 2**30 == 0 else str(storage))
        ref = dict(namespace=dns_label(namespace), name=dns_label(claim))
        volume = dns_label(name + "-" + zone)
        common = dict(storageClassName=name, accessModes=["ReadWriteOnce"], volumeMode="Filesystem")
        pv = dict(**common, capacity=size, persistentVolumeReclaimPolicy="Retain", claimRef=dict(ref),
                  local=dict(path=str(root / zone)),
                  nodeAffinity=dict(required=dict(nodeSelectorTerms=[dict(matchExpressions=[match])])))
        pvc = dict(**common, volumeName=volume, resources=dict(requests=dict(size)))
        documents.append(dict(apiVersion="v1", kind="PersistentVolume", metadata=dict(name=volume), spec=pv))
        documents.append(dict(apiVersion="v1", kind="PersistentVolumeClaim", metadata=ref, spec=pvc))
    return documents


def _key(doc):
    meta = doc["metadata"]
    return doc["kind"], meta.get("namespace"), meta["name"]


def _readback(expected, rows):
    if len(rows) == 1 and rows[0].get("kind") == "List":
        _require(rows[0]["apiVersion"] == "v1")
        rows = rows[0]["items"]
    actual = {_key(doc): doc for doc in rows}
    _require(len(rows) == len(actual) == len(expected) and set(actual) == set(map(_key, expected)))
    uids = []
    for doc in expected:
        row = actual[_key(doc)]
        meta = row["metadata"]
        uid = meta.get("uid")
        _require(isinstance(uid, str) and uid.strip() and uid not in uids and not meta.get("deletionTimestamp"))
        uids.append(uid)
        _require(row["apiVersion"] == doc["apiVersion"])
        if doc["kind"] == "StorageClass":
            _require(all(row.get(k) == doc[k] for k in ("provisioner", "reclaimPolicy", "volumeBindingMode"))
                     and not row.get("mountOptions") and not row.get("parameters"))
            continue
        wanted, spec = doc["spec"], row["spec"]
        _require(row["status"]["phase"] == "Bound")
        _require(all(spec.get(k) == wanted[k] for k in ("storageClassName", "accessModes", "volumeMode")))
        if doc["kind"] == "PersistentVolume":
            ref = wanted["claimRef"]
            pvc = actual["PersistentVolumeClaim", ref["namespace"], ref["name"]]
            binding = spec["claimRef"]
            _require(all(binding.get(k) == v for k, v in ref.items())
                     and binding.get("uid") == pvc["metadata"]["uid"])
            _require(all(spec.get(k) == wanted[k] for k in ("local", "nodeAffinity", "persistentVolumeReclaimPolicy"))
                     and not spec.get("mountOptions") and not spec.get("hostPath"))
            _require(quantity(spec["capacity"]["storage"]) == quantity(wanted["capacity"]["storage"]))
        else:
            _require(spec["volumeName"] == wanted["volumeName"] and not spec.get("dataSource")
                     and not spec.get("dataSourceRef"))
            size = quantity(wanted["resources"]["requests"]["storage"])
            _require(quantity(spec["resources"]["requests"]["storage"]) == size
                     and quantity(row["status"]["capacity"]["storage"]) == size)
    return uids


def review(layout, claims, rows=None, expected_sha256=None):
    documents = _plan(layout, claims)
    digest = None
    if rows is not None:
        # Resource versions and status timestamps may change. Names alone cannot identify recreated volumes.
        identity = dict(volumes=documents, uids=_readback(documents, rows),
                        filesystem=layout["volumes"][layout["ephemeral"]]["uuid"])
        digest = sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if expected_sha256 is not None:
        _require(digest == expected_sha256)
    return dict(manifest=dict(apiVersion="v1", kind="List", items=documents), binding_sha256=digest,
                directories_checked=False, cluster_contacted=False)
