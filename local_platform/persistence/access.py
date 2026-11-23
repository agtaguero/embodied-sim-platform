"""Give a pre-provisioned API database role only the split entry point's privileges."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from psycopg import sql
from .postgres import connect, require_schema


def grant_api_role(credential, role):
    privileges = (
        "USAGE ON SCHEMA sim_platform,sim_runs",
        "SELECT ON ALL TABLES IN SCHEMA sim_runs",
        "SELECT ON schema_migrations,domain_authority,business_work,business_events,tasks,task_attempts,remote_runs,remote_attempts,"
        "remote_pods,queue_limits,publications,execution_intents,submissions,worker_leases,observed_pods,task_events,outbox,result_candidates,"
        "remote_model_qualifications,remote_external_validations,historical_attempts,historical_records",
        "UPDATE(singleton) ON domain_authority",
        "UPDATE(queued) ON queue_limits",
        "INSERT ON tasks,submissions,task_events,outbox,worker_leases,result_candidates",
        "UPDATE(desired_state,status,stop_reason,run_deadline_at,finalize_deadline_at) ON tasks",
        "INSERT(scope,run_id),UPDATE(run_id) ON remote_runs",
        "UPDATE(pod_uid,state,started_at,heartbeat_at,bootstrap,progress,pending_reason,"
        "finished_at,result,result_sha256) ON remote_attempts",
        "UPDATE(state,expires_at,last_heartbeat_at) ON worker_leases",
        "USAGE ON SEQUENCE task_events_event_id_seq",
        "EXECUTE ON FUNCTION requeue_terminal_task(uuid,bigint,integer)",
        "SELECT ON artifact_series,artifact_uploads,artifact_upload_files,artifact_upload_parts,artifact_revisions,historical_artifact_refs",
        "INSERT ON artifact_series,artifact_uploads,artifact_upload_files,artifact_upload_parts,artifact_revisions",
        "UPDATE(last_revision) ON artifact_series",
        "UPDATE(state) ON artifact_uploads",
        "UPDATE(multipart_state,multipart_id,version_id) ON artifact_upload_files",
    )
    with closing(connect(credential)) as db, db.transaction():
        require_schema(db)
        for privilege in privileges:
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(sql.Identifier(role)))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credential-file", required=True, type=Path)
    parser.add_argument("--api-role", required=True)
    args = parser.parse_args()
    grant_api_role(args.credential_file, args.api_role)
