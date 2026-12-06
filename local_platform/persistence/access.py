"""Grant application privileges to pre-provisioned split-service roles."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

from psycopg import sql
from .postgres import connect, require_schema
from .domain import DOMAIN_FILES


def grant_api_role(credential, role):
    privileges = (
        "SELECT,INSERT,DELETE ON comparison_reports,comparison_report_chunks",
        "UPDATE(metadata,storage_bytes) ON comparison_reports",
        "EXECUTE ON FUNCTION storage_admission_open()",
        "INSERT(key_sha256, request_sha256, model_id, qualification_round) ON sim_models.qualification_requests",
        "SELECT,INSERT(request_id,task_id,archive_sha256) ON dataset_import_requests",
        "SELECT,INSERT(id,request_key,request_sha,request,target_sha) ON resource_plan_checks",
        "SELECT,INSERT(id,request_key,request_sha,request,target_sha) ON generation_plan_checks",
        "SELECT,INSERT(id,job_id) ON native_export_registrations",
        "EXECUTE ON FUNCTION cancel_inspection_request(text,text,text,text),cancel_native_export(text,text)",
        "SELECT,INSERT(identity_sha,receipt) ON resource_preflight_cache",
        "SELECT,INSERT(id,version_id,request_sha,profile_sha,document) ON asset_inspection_requests",
        "INSERT,UPDATE(document),DELETE ON sim_resources.asset_inspections",
        "INSERT,UPDATE(document) ON sim_resources.asset_inspection_cleanup",
        "INSERT ON sim_resources.asset_inspection_geometry",
        "INSERT(version_id,content_sha256,snapshot_sha256) ON sim_resources.native_resource_instances",
        "INSERT(version_id,content_sha256,snapshot_sha256) ON sim_resources.composed_task_instances",
        "INSERT(id,document),UPDATE(document),DELETE ON sim_resources.native_resource_trials",
        "INSERT(version_id,checked_at,report) ON sim_assets.managed_checks",
        "SELECT ON capture_token_key,capture_commands",
        "SELECT(id,kind,request_key,request_sha,phase,public_state,initial_response,cancel_requested,revision,last_sequence,error_status,error_detail) ON capture_requests",
        "INSERT(id,kind,request_key,request_sha,request),UPDATE(cancel_requested,last_sequence,revision,last_contact_at) ON capture_requests",
        "INSERT(session_id,command_id,sequence,expected_revision,request) ON capture_commands",
        "USAGE ON SCHEMA sim_platform,sim_runs",
        "SELECT ON ALL TABLES IN SCHEMA sim_runs",
        "SELECT ON schema_migrations,domain_authority,business_work,business_events,tasks,task_attempts,remote_runs,remote_attempts,"
        "remote_pods,queue_limits,publications,execution_intents,submissions,worker_leases,observed_pods,task_events,outbox,result_candidates,"
        "remote_model_qualifications,remote_external_validations,historical_attempts,historical_records",
        "SELECT ON domain_documents,generation_plans,generation_jobs,execution_pools,domain_artifact_paths,retained_domain_files,cluster_observations",
        "EXECUTE ON FUNCTION bind_domain_artifact(text,text,uuid,bigint,text,text,uuid,bigint),retire_resource_blob(text,text,uuid,bigint)",
        "EXECUTE ON FUNCTION inherit_generation_member(text,text,text,text)",
        "INSERT(namespace,name,contents,sha256),UPDATE(contents,sha256) ON domain_documents",
        "SELECT,INSERT ON generation_log_lines,generation_log_heads",
        "UPDATE(last_cursor,bytes) ON generation_log_heads",
        "EXECUTE ON FUNCTION stage_public_input(text,text),consume_public_input(uuid,text,text,text),release_public_input(uuid)",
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
        "SELECT(digest,manifest) ON artifact_manifests",
        "INSERT ON artifact_series,artifact_uploads,artifact_upload_files,artifact_upload_parts,artifact_revisions",
        "UPDATE(last_revision) ON artifact_series",
        "UPDATE(state) ON artifact_uploads",
        "UPDATE(multipart_state,multipart_id,version_id) ON artifact_upload_files",
    )
    with closing(connect(credential)) as db, db.transaction():
        require_schema(db)
        for domain in DOMAIN_FILES:
            schema = sql.Identifier("sim_" + domain)
            principal = sql.Identifier(role)
            db.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, principal))
            db.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(schema, principal))
            db.execute(sql.SQL("GRANT USAGE ON ALL SEQUENCES IN SCHEMA {} TO {}").format(schema, principal))
        # The domain commands retain their own validation and immutable-record constraints.
        # Execution leases, observed identities, qualification proofs and publications are
        # in sim_platform and outside the public domain writer's table list.
        domain_tables = {
            "runs": "runs logs idempotency evaluation_plans evaluation_batches benchmark_batches evaluation_deletions native_list_versions "
                    "resource_evaluation_archives protocol_executions protocol_case_attempts protocol_task_attempts",
            "protocols": "records idempotency evaluation_deletions",
            "compositions": "plans sources runs",
            "models": "models",
            "model_registry": "metadata families versions deployments",
            "external_validations": "jobs",
            "assets": "assets versions parents external_references family_splits official_registrations idempotency "
                      "managed_bindings rollout_bindings acquisition_operations official_bindings composition_operations",
            "resources": "resources versions resource_references resource_external_references resource_deletions "
                         "resource_file_checks resource_byte_objects resource_byte_gc resource_byte_scan_cursor",
            "batches": "batches claims commands batch_search",
        }
        for family in ("robodojo", "maniskill", "simpler", "robotwin_serial", "robocasa_serial", "libero"):
            domain_tables["runs"] += " " + " ".join(family + "_" + name for name in (
                "executions", "execution_keys", "stream_runs", "attempt_state", "list_definitions", "list_results"))
        for domain, tables in domain_tables.items():
            names = sql.SQL(",").join(sql.Identifier("sim_" + domain, table) for table in tables.split())
            db.execute(sql.SQL("GRANT INSERT,UPDATE,DELETE ON {} TO {}").format(names, sql.Identifier(role)))
        for privilege in privileges:
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(sql.Identifier(role)))


def grant_controller_role(credential, role):
    principal = sql.Identifier(role)
    with closing(connect(credential)) as db, db.transaction():
        require_schema(db)
        for name in ("sim_platform", *("sim_" + domain for domain in DOMAIN_FILES)):
            schema = sql.Identifier(name)
            db.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, principal))
            db.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(schema, principal))
            db.execute(sql.SQL("GRANT USAGE ON ALL SEQUENCES IN SCHEMA {} TO {}").format(schema, principal))
            if name != "sim_platform":
                db.execute(sql.SQL("GRANT INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {} TO {}").format(schema, principal))
        tables = (
            "remote_runs remote_attempts remote_pods remote_model_qualifications remote_external_validations "
            "tasks task_attempts queue_limits submissions task_events outbox worker_leases observed_pods "
            "reclamation_evidence result_candidates artifact_manifests publications execution_intents execution_pools "
            "business_work business_events input_reservations domain_documents generation_plans generation_jobs "
            "artifact_series artifact_uploads artifact_upload_files artifact_upload_parts artifact_revisions artifact_gc "
            "domain_artifact_paths generation_log_heads generation_log_lines cluster_observations capture_requests capture_commands"
        )
        names = sql.SQL(",").join(sql.Identifier("sim_platform", name) for name in tables.split())
        db.execute(sql.SQL("GRANT INSERT,UPDATE,DELETE ON {} TO {}").format(names, principal))
        for privilege in (
            "EXECUTE ON FUNCTION storage_admission_open()",
            "UPDATE(phase,document) ON asset_inspection_requests",
            "SELECT,UPDATE(phase,plan_id,error,finished_at) ON resource_plan_checks",
            "SELECT,UPDATE(phase,plan_id,error,error_status,finished_at) ON generation_plan_checks",
            "SELECT,UPDATE(phase,error,error_status,finished_at) ON native_export_registrations",
            "EXECUTE ON FUNCTION expire_prior_native_export_source(uuid)",
            "SELECT,INSERT(identity_sha,attempt_id,result_sha),UPDATE(attempt_id,result_sha) ON generation_preflight_cache",
            "EXECUTE ON FUNCTION expire_schema19_business_source(uuid)",
            "SELECT,INSERT(identity_sha,receipt) ON resource_preflight_cache",
            "EXECUTE ON FUNCTION expire_existing_business_source(uuid)",
            "UPDATE(dataset_id,registration_warning,error,retry_at,publication_deadline,preview) ON dataset_import_requests",
            "UPDATE(singleton) ON domain_authority",
            "UPDATE(holder,epoch,expires_at) ON controller_leases",
            "EXECUTE ON FUNCTION business_slots(text,integer,boolean),expire_domain_business_source(uuid)",
            "EXECUTE ON FUNCTION expire_business_source(uuid),release_input_reservation(uuid),requeue_terminal_task(uuid,bigint,integer)",
            "EXECUTE ON FUNCTION stage_public_input(text,text),consume_public_input(uuid,text,text,text),release_public_input(uuid)",
            "EXECUTE ON FUNCTION bind_domain_artifact(text,text,uuid,bigint,text,text,uuid,bigint),retire_resource_blob(text,text,uuid,bigint)",
            "EXECUTE ON FUNCTION inherit_generation_member(text,text,text,text)",
        ):
            db.execute(sql.SQL("GRANT " + privilege + " TO {}").format(principal))


def grant_storage_monitor(credential, role):
    principal = sql.Identifier(role)
    with connect(credential) as db, db.transaction():
        require_schema(db)
        db.execute(sql.SQL("GRANT USAGE ON SCHEMA sim_platform TO {}").format(principal))
        db.execute(sql.SQL("GRANT EXECUTE ON FUNCTION report_workstation_storage(uuid,bigint) TO {}").format(principal))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credential-file", required=True, type=Path)
    role = parser.add_mutually_exclusive_group(required=True)
    role.add_argument("--api-role")
    role.add_argument("--controller-role")
    role.add_argument("--storage-monitor-role")
    args = parser.parse_args()
    if args.api_role:
        grant_api_role(args.credential_file, args.api_role)
    elif args.controller_role:
        grant_controller_role(args.credential_file, args.controller_role)
    else:
        grant_storage_monitor(args.credential_file, args.storage_monitor_role)
