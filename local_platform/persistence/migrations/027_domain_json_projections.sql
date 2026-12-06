-- Preserve escaped control characters in every queued domain document.
CREATE OR REPLACE FUNCTION business_projection(family text, row_data jsonb, OUT lane text, OUT source text, OUT phase text)
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE body jsonb; status text;
BEGIN
    lane=family; source=row_data->>'id';
    CASE family
    WHEN 'run' THEN
        body=sim_platform.run_projection(row_data->>'payload');
        IF body->>'protocol_task_controller_id' IS NOT NULL THEN RETURN; END IF;
        status=row_data->>'status';
    WHEN 'generation' THEN source=row_data->>'job_id'; status=row_data->>'status';
    WHEN 'external-validation' THEN status=sim_platform.run_projection(row_data->>'payload')->>'status';
    WHEN 'acquisition','composition' THEN status=sim_platform.run_projection(row_data->>'record')->>'status';
    WHEN 'qualification' THEN
        body=sim_platform.run_projection(row_data->>'payload');
        IF coalesce(body->>'cluster_model_kind','') NOT IN ('vla','robotwin','robocasa') THEN RETURN; END IF;
        lane='qualification-' || (body->>'cluster_model_kind'); status=body->>'status';
        IF status='VALIDATING' THEN status=CASE WHEN body->>'validation_stage'='queued' THEN 'QUEUED' ELSE 'RUNNING' END; END IF;
        IF body->>'validation_stage'='cancelled' THEN status='CANCELLED'; END IF;
    WHEN 'batch' THEN
        status=sim_platform.run_projection(row_data->>'state')->>'status';
        IF status='RUNNING' THEN status='QUEUED'; ELSIF status='READY' THEN RETURN; END IF;
    ELSE RAISE EXCEPTION 'Unregistered business queue family';
    END CASE;
    phase=CASE upper(status)
        WHEN 'QUEUED' THEN 'QUEUED' WHEN 'RUNNING' THEN 'ACTIVE' WHEN 'PUBLISHING' THEN 'ACTIVE'
        WHEN 'CANCELLING' THEN 'CANCELLING' WHEN 'CANCELLED' THEN 'CANCELLED'
        WHEN 'SUCCEEDED' THEN 'SUCCEEDED' WHEN 'COMPLETE' THEN 'SUCCEEDED' WHEN 'COMPLETED' THEN 'SUCCEEDED'
        WHEN 'READY' THEN 'SUCCEEDED' WHEN 'PASSED' THEN 'SUCCEEDED' WHEN 'VERIFIED' THEN 'SUCCEEDED'
        WHEN 'FAILED' THEN 'FAILED' WHEN 'BLOCKED' THEN 'FAILED' WHEN 'REJECTED' THEN 'FAILED'
        WHEN 'INTERRUPTED' THEN 'FAILED' WHEN 'PARTIAL' THEN 'FAILED' WHEN 'INCOMPLETE' THEN 'FAILED' WHEN 'PARTIAL_SUCCESS' THEN 'FAILED' WHEN 'BUDGET_EXHAUSTED' THEN 'FAILED' WHEN 'STOPPED' THEN 'FAILED' END;
END $$;

CREATE OR REPLACE FUNCTION expire_domain_business_source(candidate uuid) RETURNS boolean
LANGUAGE plpgsql SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE item business_work; domain_name text; changes jsonb; modified bytea;
BEGIN
    SELECT * INTO item FROM business_work WHERE id=candidate;
    IF NOT FOUND THEN RETURN false; END IF;
    domain_name=CASE item.lane WHEN 'run' THEN 'runs' WHEN 'generation' THEN 'generation-documents'
        WHEN 'batch' THEN 'batches' WHEN 'external-validation' THEN 'external_validations'
        WHEN 'acquisition' THEN 'assets' WHEN 'composition' THEN 'assets' ELSE 'models' END;
    PERFORM pg_advisory_xact_lock(hashtextextended(domain_name,943));
    SELECT * INTO item FROM business_work WHERE id=candidate AND state IN ('QUEUED','DISPATCHED','ACTIVE')
        AND queue_deadline_at<=clock_timestamp() AND (charged OR EXISTS (
            SELECT 1 FROM input_reservations WHERE parent_work_id=candidate AND uses_parent_slot)) FOR UPDATE;
    IF NOT FOUND THEN RETURN false; END IF;
    IF item.charged THEN PERFORM business_slots(item.project_id,-1); END IF;
    PERFORM release_input_reservation(id) FROM input_reservations WHERE parent_work_id=item.id AND uses_parent_slot;
    UPDATE business_work SET charged=false,state='EXPIRED',reason='QUEUE_DEADLINE' WHERE id=item.id;
    changes=jsonb_build_object('error','QUEUE_DEADLINE','finished_at',clock_timestamp());
    CASE item.lane
    WHEN 'run' THEN
        UPDATE sim_runs.runs SET status='failed',payload=run_json_text(run_projection(payload) || changes ||
            '{"status":"failed","phase":"queue_expired"}'::jsonb) WHERE id=item.source_id;
    WHEN 'generation' THEN
        SELECT convert_to(run_json_text(run_projection(convert_from(contents,'UTF8')) || changes ||
            '{"status":"failed","stopped_reason":"QUEUE_DEADLINE"}'::jsonb),'UTF8') INTO modified
            FROM domain_documents WHERE namespace='jobs' AND name=item.source_id || '.json' FOR UPDATE;
        UPDATE domain_documents SET contents=modified,sha256=encode(sha256(modified),'hex')
            WHERE namespace='jobs' AND name=item.source_id || '.json';
    WHEN 'batch' THEN
        UPDATE sim_batches.batches SET state=run_json_text(run_projection(state) ||
            '{"status":"BLOCKED","reason":"QUEUE_DEADLINE","active_since":null}'::jsonb) WHERE id=item.source_id;
    WHEN 'external-validation' THEN
        UPDATE sim_external_validations.jobs SET payload=run_json_text(run_projection(payload) || changes || '{"status":"FAILED"}'::jsonb)
            WHERE id=item.source_id;
    WHEN 'acquisition' THEN
        UPDATE sim_assets.acquisition_operations SET record=run_json_text(run_projection(record) || changes || '{"status":"FAILED"}'::jsonb)
            WHERE id=item.source_id;
        DELETE FROM sim_assets.external_references WHERE owner_kind='OFFICIAL_ACQUISITION' AND owner_id=item.source_id;
    WHEN 'composition' THEN
        UPDATE sim_assets.composition_operations SET record=run_json_text(run_projection(record) || changes || '{"status":"FAILED"}'::jsonb)
            WHERE id=item.source_id;
        DELETE FROM sim_assets.external_references WHERE owner_kind='DATASET_COMPOSITION' AND owner_id=item.source_id;
    ELSE
        UPDATE sim_models.models SET payload=run_json_text(run_projection(payload) || changes ||
            '{"status":"BLOCKED","validation_stage":"queue_expired","model_ready":false}'::jsonb) WHERE id=item.source_id;
    END CASE;
    RETURN true;
END $$;

CREATE OR REPLACE FUNCTION project_generation_document() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE body jsonb;
BEGIN
    body := sim_platform.run_projection(convert_from(NEW.contents,'UTF8'));
    IF body->>'id' IS NULL OR NEW.name <> (body->>'id') || '.json' THEN
        RAISE EXCEPTION 'Generation document key differs from its retained ID';
    END IF;
    IF NEW.namespace='plans' THEN
        INSERT INTO generation_plans(plan_id,status,plan_sha256)
            VALUES(body->>'id',body->>'status',body->>'sha256')
            ON CONFLICT(plan_id) DO UPDATE SET status=excluded.status,plan_sha256=excluded.plan_sha256;
    ELSE
        INSERT INTO generation_jobs(job_id,plan_id,retry_of,lineage_id,status,created_at)
            VALUES(body->>'id',body->>'plan_id',body->>'retry_of',body->>'lineage_id',body->>'status',body->>'created_at')
            ON CONFLICT(job_id) DO UPDATE SET status=excluded.status;
        IF EXISTS (SELECT 1 FROM generation_jobs WHERE job_id=body->>'id'
            AND (plan_id,retry_of,lineage_id,created_at) IS DISTINCT FROM
                (body->>'plan_id',body->>'retry_of',body->>'lineage_id',body->>'created_at')) THEN
            RAISE EXCEPTION 'Generation job identity or lineage changed';
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

ALTER TABLE artifact_uploads ADD COLUMN diagnostic_scan_at timestamptz;

-- Each container with a GPU limit reserves an exclusive physical device.
-- CPU and single-container jobs each consume one unit.
CREATE FUNCTION execution_pool_slots(spec text) RETURNS integer
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT greatest(1, ((total > peer)::integer + (peer > 0)::integer))
    FROM (SELECT coalesce((s #>> '{requirements,gpu_memory_mib}')::bigint,0) AS total,
                 coalesce((s #>> '{profile_snapshot,topology,policy_resources,gpu_memory_mib}')::bigint,
                          (s #>> '{profile_snapshot,topology,simulator_resources,gpu_memory_mib}')::bigint,0) AS peer
          FROM (SELECT spec::jsonb AS s) document) quantities
$$;
