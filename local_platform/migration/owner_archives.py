"""Attach a verified owner recovery point to its active object-backed catalogue."""

from hashlib import sha256
import json

from psycopg import sql

from local_platform.cluster_execution.artifact_store.repository import parse_ref
from local_platform.persistence.postgres import connect, require_schema


def lock_owner_catalogue(db, authority):
    """Hold the same writer locks as the domain repositories through the restore."""
    require_schema(db)
    row = db.execute(
        "SELECT instance_id::text,state FROM domain_authority WHERE singleton FOR SHARE"
    ).fetchone()
    if row != (str(authority), "ACTIVE") or db.execute("SELECT 1 FROM invited_project_members LIMIT 1").fetchone():
        raise ValueError("The destination must be the enrolled owner's active authority")
    for domain in ("assets", "generation-documents", "models"):
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,943))", (domain,))


def bind_dataset_archive(db, dataset_id, catalogue_digest, receipt):
    artifact, revision = parse_ref(receipt["ref"], "default")
    if receipt["id"] != dataset_id:
        raise ValueError("Dataset and archive registration differ")
    values = (catalogue_digest, receipt["source_sha256"], artifact, revision, receipt["manifest_sha256"])
    existing = db.execute(
        """SELECT catalog_sha256,source_sha256,artifact_id::text,revision,revision_sha256
        FROM restored_dataset_archives WHERE project_id='default' AND dataset_id=%s""", (dataset_id,)
    ).fetchone()
    if existing is not None:
        if existing != values:
            raise ValueError("The retained dataset has a different frozen archive")
        return False
    db.execute(
        """INSERT INTO restored_dataset_archives
        (project_id,dataset_id,catalog_sha256,source_sha256,artifact_id,revision,revision_sha256)
        VALUES('default',%s,%s,%s,%s,%s,%s)""", (dataset_id, *values)
    )
    return True


def retain_document(db, namespace, name, raw):
    digest = sha256(raw).hexdigest()
    inserted = db.execute(
        """INSERT INTO domain_documents(namespace,name,contents,sha256) VALUES(%s,%s,%s,%s)
        ON CONFLICT(namespace,name) DO NOTHING""", (namespace, name, raw, digest)
    ).rowcount
    if not inserted and db.execute(
        "SELECT contents,sha256 FROM domain_documents WHERE namespace=%s AND name=%s", (namespace, name)
    ).fetchone() != (raw, digest):
        raise ValueError(f"Existing registration differs from the recovery point: {namespace}/{name}")
    return bool(inserted)


def restore_model_registration(db, identifier, source, catalogue_digest, receipt):
    """Keep the original identity. Proof of target-image qualification is generated on the target."""
    artifact, revision = parse_ref(receipt["ref"], "default")
    model = json.loads(source)
    if model["id"] != identifier or receipt["id"] != identifier:
        raise ValueError("Model and source registration differ")
    row = db.execute(
        """SELECT f.sha256 FROM artifact_revisions r JOIN artifact_uploads u ON u.id=r.upload_id
        JOIN artifact_upload_files f ON f.upload_id=u.id AND f.path='registration/model.json'
        WHERE r.project_id='default' AND r.artifact_id=%s AND r.revision=%s AND r.manifest_sha256=%s
          AND u.actor_id='owner-catalog-migration' AND u.state='COMMITTED' AND u.provenance_kind='IMPORT'
          AND u.request_key=%s AND u.provenance->>'registered_id'=%s
          AND u.provenance->>'source'='independent-owner-backup' AND u.provenance->>'source_sha256'=%s
          AND f.version_id IS NOT NULL""",
        (artifact, revision, receipt["manifest_sha256"], f"owner-archive:{identifier}:{catalogue_digest}",
         identifier, receipt["source_sha256"]),
    ).fetchone()
    if row != (sha256(source).hexdigest(),):
        raise ValueError("Frozen model record is missing or differs from its original registration")
    retained = {"ref": receipt["ref"], "sha256": receipt["manifest_sha256"]}
    identity = {k: model[k] for k in ("id", "algorithm", "benchmark_id", "execution_profile", "model_kind", "io_profile_id")}
    active = dict(identity, name=model["name"], created_at=model["created_at"], training=model.get("training"),
                  retained_model_artifact=retained, status="BLOCKED", model_ready=False, validation=None,
                  native_control_verified=False, validation_stage="target_qualification_required",
                  error="The registered model requires qualification on the destination image.")
    inserted = db.execute(
        "INSERT INTO sim_models.models(id,payload) VALUES(%s,%s) ON CONFLICT(id) DO NOTHING",
        (identifier, json.dumps(active, ensure_ascii=False, sort_keys=True)),
    ).rowcount
    if not inserted:
        current = json.loads(db.execute("SELECT payload FROM sim_models.models WHERE id=%s", (identifier,)).fetchone()[0])
        if current.get("retained_model_artifact") != retained or any(current.get(k) != v for k, v in identity.items()):
            raise ValueError("Existing model identity differs from the frozen registration")
    return bool(inserted)


def grant_owner_importer(credential, role):
    principal = sql.Identifier(role)
    with connect(credential) as db, db.transaction():
        require_schema(db)
        for privilege in (
            "USAGE ON SCHEMA sim_platform,sim_assets,sim_models",
            "SELECT ON schema_migrations,domain_authority,invited_project_members,retained_domain_files,"
            "artifact_revisions,artifact_uploads,artifact_upload_files",
            "UPDATE(singleton) ON domain_authority",
            "SELECT,INSERT ON restored_dataset_archives,domain_documents,sim_models.models,"
            "sim_assets.assets,sim_assets.versions,sim_assets.managed_bindings,sim_assets.managed_checks",
            "SELECT,INSERT,UPDATE(status,plan_sha256) ON generation_plans",
            "SELECT,INSERT,UPDATE(status) ON generation_jobs",
            "USAGE ON SEQUENCE sim_models.models__ordinal_seq",
            "SELECT,USAGE,UPDATE ON SEQUENCE sim_assets.managed_checks_id_seq",
        ):
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(principal))
