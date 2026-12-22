"""Apply a site's reviewed decision on one ambiguous, already reclaimed input write."""

from contextlib import ExitStack, closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from local_platform.cluster_execution.configuration import ClusterConfiguration
from local_platform.cluster_execution.executor import ClusterExecutor
from local_platform.cluster_execution.kubernetes import KubernetesClient
from local_platform.cluster_execution.models import canonical_json
from local_platform.cluster_execution.store import AttemptStore
from local_platform.native.content import file_digest
from local_platform.persistence.freeze import ordinary_path, ownership, require_sqlite_file_root


def _read_audit(path, pin, evidence, target):
    with Path(path).open("rb") as stream:
        data = stream.read(16385)
    if len(data) > 16384 or sha256(data).hexdigest() != pin:
        raise ValueError("Input audit exceeds 16 KiB or differs from its site-approved digest")
    audit = json.loads(data)
    keys = {"schema", "target", "decision", "reviewer", "reviewed_at", "evidence_refs", "evidence_sha256"}
    if (not isinstance(audit, dict) or set(audit) != keys
            or audit["schema"] != "sim-platform-input-write-audit.v1"
            or canonical_json(audit["target"]) != canonical_json(target)
            or audit["decision"] != "all-creates-settled-and-object-absent"):
        raise ValueError("Audit decision does not cover this exact cluster input and cleanup")
    refs = audit["evidence_refs"]
    if (not isinstance(refs, list) or not refs or len(refs) > 32
            or any(not isinstance(value, str) or not value.strip() or not value.isprintable()
                   or len(value) > 512 for value in [audit["reviewer"], *refs])):
        raise ValueError("Expected a reviewer and references to retained site audit evidence")
    try:
        reviewed = datetime.fromisoformat(audit["reviewed_at"].replace("Z", "+00:00"))
        reclaimed = datetime.fromisoformat(target["cleanup_at"])
        if reviewed.tzinfo is None or not reclaimed <= reviewed <= datetime.now(reviewed.tzinfo):
            raise ValueError
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Review must cover the attempt through its confirmed reclamation") from exc
    if not Path(evidence).is_file():
        raise ValueError("Missing retained site evidence")
    original = file_digest(evidence)
    if original == sha256(b"").hexdigest() or original != audit["evidence_sha256"]:
        raise ValueError("Site evidence is empty or differs from the approved audit")


def _namespace_uid(client):
    # A service URL and namespace name can both repeat in a different cluster.
    namespace = client._request("GET", "/api/v1/namespaces/" + client.namespace)
    meta = namespace.get("metadata", {})
    if (namespace.get("kind") != "Namespace" or meta.get("name") != client.namespace
            or not isinstance(meta.get("uid"), str) or not meta["uid"] or meta.get("deletionTimestamp")):
        raise ValueError("Expected the original live Kubernetes namespace")
    return meta["uid"]


def resolve(store, client, attempt_id, kind, audit=None):
    with store.input_guard(attempt_id) as acquired:
        if not acquired:
            raise RuntimeError("Another controller is reconciling this attempt's inputs")
        with store.lock:
            row = store.database.execute(
                """SELECT attempt_id,fencing_token,request_sha256,namespace,job_name,created_at,cleanup_at,
                          cleanup_complete,objects_cleaned,pending_input,input_audit_sha256
                   FROM remote_attempts WHERE attempt_id=?""", (attempt_id,)
            ).fetchone()
        if row is None or row["namespace"] != client.namespace or not row["cleanup_complete"] or not row["cleanup_at"]:
            raise ValueError("Expected a reclaimed attempt in the selected namespace")
        pin = row["input_audit_sha256"]
        receipt = {"attempt_id": attempt_id, "audit_sha256": pin, "objects_cleaned": bool(row["objects_cleaned"])}
        if pin and not audit:
            return receipt
        if not pin and (row["pending_input"] != kind or row["objects_cleaned"]):
            raise ValueError("The attempt has no outstanding write of the selected kind")
        secret, config_map = ClusterExecutor._names(row)
        name, get = {"Secret": (secret, client.get_secret), "ConfigMap": (config_map, client.get_config_map)}[kind]
        target = {key: row[key] for key in ("attempt_id", "fencing_token", "request_sha256", "created_at", "cleanup_at",
                                             "namespace")}
        target.update(namespace_uid=_namespace_uid(client), kind=kind, name=name)
        if audit:
            _read_audit(*audit, target)
            if pin:
                if pin != audit[1]:
                    raise ValueError("A different audit already resolved this write")
                return receipt
        if get(name) is not None:
            raise ValueError("The input exists; use the controller's UID-bound reconciliation")
        if not audit:
            return {"target": target}
        if _namespace_uid(client) != target["namespace_uid"]:
            raise ValueError("Namespace changed during the input check")
        # No transaction spans the API reads. Cancellation/reclamation has already fenced
        # new writers. GC still has to inspect both objects and complete its own intent.
        with store.transaction(attempt_id=attempt_id):
            changed = store.database.execute(
                """UPDATE remote_attempts SET pending_input=NULL,input_audit_sha256=?
                   WHERE attempt_id=? AND fencing_token=? AND pending_input=? AND cleanup_complete=1
                     AND objects_cleaned=0 AND input_audit_sha256 IS NULL""",
                (audit[1], attempt_id, row["fencing_token"], kind),
            )
            if changed.rowcount != 1:
                raise RuntimeError("Input reconciliation state changed during review")
        return dict(receipt, audit_sha256=audit[1])


def reconcile(args):
    if not re.fullmatch(r"attempt-[0-9a-f]{32}", args.attempt_id):
        raise ValueError("Expected an exact attempt ID")
    config = ClusterConfiguration.load(args.cluster_config)
    with ExitStack() as stack:
        if args.sqlite_root:
            root = ordinary_path(args.sqlite_root, strict=True)
            if not ordinary_path(root / "cluster-attempts.sqlite3").is_file():
                raise ValueError("Select an existing SQLite attempt ledger")
            stack.enter_context(ownership(root, exclusive=False))
            require_sqlite_file_root(root)
            store = AttemptStore(root)
        else:
            from local_platform.cluster_execution.ledger.attempt_store import PostgresAttemptStore
            from local_platform.cluster_execution.ledger.postgres_attempts import PostgresAttemptDatabase

            scratch = stack.enter_context(TemporaryDirectory())
            store = PostgresAttemptStore(scratch, database=PostgresAttemptDatabase(args.credential_file, None))
        stack.enter_context(closing(store))
        client = stack.enter_context(closing(KubernetesClient.from_configuration(config)))
        return resolve(store, client, args.attempt_id, args.kind, args.apply_audit)
