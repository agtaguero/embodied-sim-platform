"""Read retired cluster attempts without granting callbacks, retries or runtime qualification."""

from __future__ import annotations

from hashlib import sha256
import json


def retired_attempt(connection, *, attempt_id=None, scope=None, run_id=None):
    if attempt_id is not None:
        condition = "attempt_id=%s"
        parameters = (attempt_id,)
    else:
        condition = "scope=%s AND run_id=%s"
        parameters = (scope, run_id)
    row = connection.execute(
        "SELECT document,digest,source_id FROM sim_platform.historical_attempts WHERE "
        + condition
        + " ORDER BY fencing_token DESC LIMIT 1",
        parameters,
    ).fetchone()
    if row is None:
        return None
    raw, digest, source = (row[i] for i in range(3))
    if sha256(raw.encode()).hexdigest() != digest:
        raise ValueError("Historical attempt digest differs from its frozen evidence")
    document = json.loads(raw)
    if not document.get("cleanup_complete") or not document.get("objects_cleaned"):
        raise ValueError("Imported attempts require verified worker and object reclamation")
    from local_platform.cluster_execution.store import AttemptStore

    visible = AttemptStore._public(document)
    visible["historical_source_id"] = str(source)
    visible["historical_qualifications"] = []
    for item in connection.execute(
        """SELECT document,digest FROM sim_platform.historical_records
        WHERE source_id=%s AND domain='cluster' AND collection IN ('remote_model_qualifications','remote_external_validations')
        AND document::jsonb->>'attempt_id'=%s ORDER BY collection,key""",
        (source, visible["attempt_id"]),
    ):
        raw, digest = item[0], item[1]
        if sha256(raw.encode()).hexdigest() != digest:
            raise ValueError("Historical qualification evidence changed")
        visible["historical_qualifications"].append(json.loads(raw))
    return visible


def archived_detail(credential, attempt_id):
    from local_platform.persistence.postgres import connect, require_schema

    with connect(credential) as db:
        require_schema(db)
        value = retired_attempt(db, attempt_id=attempt_id)
        if value is None:
            raise KeyError("No historical cluster attempt has this ID")
        return value
