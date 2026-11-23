-- Domain IDs and native execution units remain in their source tables. Each accepted round can own
-- several qualified invocations, or none if cancelled while queued. A retry retains the previous round.
CREATE TABLE business_work (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    parent_work_id uuid REFERENCES business_work(id),
    lane text NOT NULL,
    source_id text NOT NULL,
    round integer NOT NULL CHECK(round>0),
    state text NOT NULL CHECK(state IN ('QUEUED','DISPATCHED','ACTIVE','CANCELLING','RECOVERY_REQUIRED','SUCCEEDED','FAILED','CANCELLED','EXPIRED')),
    enqueued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    queue_deadline_at timestamptz NOT NULL,
    claimed_at timestamptz,
    claimed_by uuid,
    reason text,
    charged boolean NOT NULL DEFAULT true,
    source_cancelled boolean NOT NULL DEFAULT false,
    revision bigint NOT NULL DEFAULT 1,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(lane,source_id,round)
);
CREATE UNIQUE INDEX one_open_business_round ON business_work(lane,source_id)
    WHERE state IN ('QUEUED','DISPATCHED','ACTIVE','CANCELLING','RECOVERY_REQUIRED');
CREATE INDEX waiting_business_work ON business_work(lane,enqueued_at,id) WHERE state='QUEUED';
CREATE INDEX expiring_business_work ON business_work(queue_deadline_at) WHERE state='QUEUED';
CREATE TRIGGER business_work_revision BEFORE UPDATE ON business_work FOR EACH ROW EXECUTE FUNCTION bump_revision();
ALTER TABLE tasks ADD COLUMN parent_work_id uuid REFERENCES business_work(id);
CREATE INDEX tasks_by_parent_work ON tasks(parent_work_id) WHERE parent_work_id IS NOT NULL;
CREATE TABLE business_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    work_id uuid NOT NULL REFERENCES business_work(id),
    revision bigint NOT NULL,
    state text NOT NULL,
    reason text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(work_id,revision)
);
CREATE FUNCTION business_event() RETURNS trigger LANGUAGE plpgsql SET search_path=sim_platform,pg_temp AS $$
BEGIN
    IF TG_OP='UPDATE' AND OLD.revision=NEW.revision THEN RETURN NULL; END IF;
    INSERT INTO business_events(work_id,revision,state,reason) VALUES(NEW.id,NEW.revision,NEW.state,NEW.reason);
    PERFORM pg_notify('sim_platform_work',NEW.id::text);
    RETURN NULL;
END $$;
CREATE TRIGGER business_event AFTER INSERT OR UPDATE ON business_work FOR EACH ROW EXECUTE FUNCTION business_event();

-- These are the very same project/global counter rows used by remote invocation admission.
CREATE FUNCTION business_slots(project text,delta integer,existing boolean DEFAULT false) RETURNS integer
LANGUAGE plpgsql SET search_path=sim_platform,pg_temp AS $$
DECLARE global_limit queue_limits; project_limit queue_limits;
BEGIN
    SELECT * INTO STRICT global_limit FROM queue_limits WHERE category='global' AND name='global' FOR UPDATE;
    SELECT * INTO project_limit FROM queue_limits WHERE category='project' AND name=project FOR UPDATE;
    IF NOT FOUND OR delta=1 AND NOT existing AND (NOT global_limit.accepting OR NOT project_limit.accepting) THEN
        RAISE EXCEPTION USING ERRCODE='P0503', MESSAGE='ADMISSION_PAUSED';
    END IF;
    IF delta=1 AND NOT existing AND (global_limit.queued>=global_limit.capacity OR project_limit.queued>=project_limit.capacity) THEN
        RAISE EXCEPTION USING ERRCODE='P0429', MESSAGE='QUEUE_FULL';
    END IF;
    IF delta NOT IN (1,-1) THEN RAISE EXCEPTION 'Invalid business queue adjustment'; END IF;
    UPDATE queue_limits SET queued=queued+delta WHERE (category,name) IN (('global','global'),('project',project));
    RETURN least(global_limit.queue_wait_seconds,project_limit.queue_wait_seconds);
END $$;

-- Admission precedes copying inputs. A receipt exchanges its reservation for the
-- domain/invocation queue slot in the same transaction, retaining its DB-clock deadline.
CREATE TABLE input_reservations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id text NOT NULL,
    lane text NOT NULL,
    source_id text NOT NULL,
    parent_work_id uuid REFERENCES business_work(id),
    deadline_at timestamptz NOT NULL,
    uses_parent_slot boolean NOT NULL DEFAULT false,
    UNIQUE(project_id,lane,source_id)
);
CREATE INDEX expired_input_reservations ON input_reservations(deadline_at);
CREATE FUNCTION release_input_reservation(reservation uuid) RETURNS void
LANGUAGE plpgsql SET search_path=sim_platform,pg_temp AS $$
DECLARE slot input_reservations;
BEGIN
    DELETE FROM input_reservations WHERE id=reservation RETURNING * INTO slot;
    IF FOUND THEN PERFORM business_slots(slot.project_id,-1); END IF;
END $$;

CREATE FUNCTION sync_business_work(kind text,source text,phase text,existing boolean DEFAULT false) RETURNS uuid
LANGUAGE plpgsql SET search_path=sim_platform,pg_temp AS $$
DECLARE prior business_work; work uuid; seconds integer; parent uuid; slot input_reservations; child tasks; event bigint;
BEGIN
    IF phase IS NULL OR (SELECT state FROM domain_authority WHERE singleton)<>'ACTIVE' THEN RETURN NULL; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array(kind,source)::text,3486));
    SELECT * INTO prior FROM business_work WHERE lane=kind AND source_id=source ORDER BY round DESC LIMIT 1 FOR UPDATE;
    IF phase='QUEUED' THEN
        IF prior.state='CANCELLING' THEN RAISE EXCEPTION USING ERRCODE='P0409',MESSAGE='PRIOR_WORK_UNRECLAIMED'; END IF;
        IF prior.state IN ('QUEUED','DISPATCHED','ACTIVE','CANCELLING','RECOVERY_REQUIRED') THEN RETURN prior.id; END IF;
        parent=nullif(current_setting('sim_platform.executing_work',true),'')::uuid;
        IF parent IS NOT NULL AND NOT EXISTS (SELECT 1 FROM business_work WHERE id=parent AND state IN ('ACTIVE','DISPATCHED')
            AND claimed_by=nullif(current_setting('sim_platform.dispatch_owner',true),'')::uuid FOR UPDATE) THEN
            RAISE EXCEPTION USING ERRCODE='P0409',MESSAGE='PARENT_WORK_CANCELLED';
        END IF;
        DELETE FROM input_reservations WHERE project_id='default' AND lane='domain:' || kind AND source_id=source
            AND id=nullif(current_setting('sim_platform.input_reservation',true),'')::uuid RETURNING * INTO slot;
        IF FOUND THEN
            IF slot.deadline_at<=clock_timestamp() THEN RAISE EXCEPTION USING ERRCODE='P0409',MESSAGE='QUEUE_DEADLINE'; END IF;
        ELSIF kind='generation' AND nullif(current_setting('sim_platform.input_reservation',true),'') IS NOT NULL THEN
            RAISE EXCEPTION USING ERRCODE='P0409',MESSAGE='QUEUE_DEADLINE_OR_RESERVATION_LOST';
        ELSE
            seconds=business_slots('default',1,existing);
        END IF;
        INSERT INTO business_work(project_id,parent_work_id,lane,source_id,round,state,queue_deadline_at)
            VALUES('default',parent,kind,source,coalesce(prior.round,0)+1,'QUEUED',coalesce(slot.deadline_at,clock_timestamp()+make_interval(secs=>seconds)))
            RETURNING id INTO work;
        RETURN work;
    END IF;
    IF prior.id IS NULL THEN
        IF existing AND phase='ACTIVE' THEN
            INSERT INTO business_work(project_id,lane,source_id,round,state,queue_deadline_at,claimed_at,reason,charged)
                VALUES('default',kind,source,1,'RECOVERY_REQUIRED',clock_timestamp(),clock_timestamp(),'PREEXISTING_ACTIVE',false) RETURNING id INTO work;
            RETURN work;
        END IF;
        RETURN NULL;
    END IF;
    IF prior.state=phase OR prior.state IN ('SUCCEEDED','FAILED','CANCELLED','EXPIRED') THEN RETURN prior.id; END IF;
    IF prior.charged AND phase IN ('CANCELLED','CANCELLING','SUCCEEDED','FAILED','EXPIRED') THEN
        PERFORM business_slots(prior.project_id,-1);
        UPDATE business_work SET charged=false WHERE id=prior.id;
    END IF;
    IF phase IN ('CANCELLED','CANCELLING') THEN
        PERFORM release_input_reservation(id) FROM input_reservations WHERE parent_work_id=prior.id;
        -- Each child independently fences callbacks and requires its own trusted termination evidence.
        FOR child IN SELECT * FROM tasks WHERE parent_work_id=prior.id AND desired_state='RUN'
            AND status NOT IN ('SUCCEEDED','FAILED','EXPIRED','CANCELLED') ORDER BY id FOR UPDATE LOOP
            IF child.status='QUEUED' THEN PERFORM business_slots(child.project_id,-1); END IF;
            UPDATE tasks SET desired_state='CANCEL',status=CASE WHEN status='QUEUED' THEN 'CANCELLED' ELSE 'CANCELLING' END,
                stop_reason='BUSINESS_CANCELLED' WHERE id=child.id RETURNING * INTO child;
            UPDATE worker_leases SET state='REVOKED' WHERE attempt_id=child.current_attempt_id AND state='ACTIVE';
            INSERT INTO task_events(task_id,revision,event_type,payload) VALUES(child.id,child.revision,'CANCEL_REQUESTED',
                jsonb_build_object('reason','BUSINESS_CANCELLED','work_id',prior.id)) RETURNING event_id INTO event;
            INSERT INTO outbox(event_id) VALUES(event);
        END LOOP;
    END IF;
    IF phase='CANCELLED' THEN
        UPDATE business_work SET source_cancelled=true WHERE id=prior.id AND NOT source_cancelled;
        IF EXISTS (SELECT 1 FROM tasks t JOIN task_attempts a ON a.task_id=t.id WHERE t.parent_work_id=prior.id AND NOT a.reclaimed)
            THEN phase='CANCELLING'; END IF;
    END IF;
    UPDATE business_work SET state=phase,claimed_at=CASE WHEN phase='ACTIVE' THEN coalesce(claimed_at,clock_timestamp()) ELSE claimed_at END
        WHERE id=prior.id AND state<>phase;
    RETURN prior.id;
END $$;

-- Only the fields used by each real domain to enqueue/finish work are projected. Plans and passive
-- protocol history never enqueue work. Interactive action packets do not constitute new tasks.
CREATE FUNCTION business_projection(family text, row_data jsonb, OUT lane text, OUT source text, OUT phase text)
LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE body jsonb; status text;
BEGIN
    lane=family; source=row_data->>'id';
    CASE family
    WHEN 'run' THEN
        body=(row_data->>'payload')::jsonb;
        IF body->>'protocol_task_controller_id' IS NOT NULL THEN RETURN; END IF;
        status=row_data->>'status';
    WHEN 'generation' THEN source=row_data->>'job_id'; status=row_data->>'status';
    WHEN 'external-validation' THEN status=(row_data->>'payload')::jsonb->>'status';
    WHEN 'acquisition','composition' THEN status=(row_data->>'record')::jsonb->>'status';
    WHEN 'qualification' THEN
        body=(row_data->>'payload')::jsonb;
        IF coalesce(body->>'cluster_model_kind','') NOT IN ('vla','robotwin','robocasa') THEN RETURN; END IF;
        lane='qualification-' || (body->>'cluster_model_kind'); status=body->>'status';
        IF status='VALIDATING' THEN status=CASE WHEN body->>'validation_stage'='queued' THEN 'QUEUED' ELSE 'RUNNING' END; END IF;
        IF body->>'validation_stage'='cancelled' THEN status='CANCELLED'; END IF;
    WHEN 'batch' THEN
        status=(row_data->>'state')::jsonb->>'status';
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
CREATE FUNCTION project_business_queue() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,sim_platform,pg_temp AS $$
DECLARE observed record; before record; controller uuid;
BEGIN
    SELECT * INTO observed FROM business_projection(TG_ARGV[0],to_jsonb(NEW));
    IF observed.phase IS NULL THEN RETURN NULL; END IF;
    IF TG_OP='UPDATE' THEN
        SELECT * INTO before FROM business_projection(TG_ARGV[0],to_jsonb(OLD));
        IF before.phase IS NOT DISTINCT FROM observed.phase THEN RETURN NULL; END IF;
    END IF;
    controller=nullif(current_setting('sim_platform.executing_work',true),'')::uuid;
    IF controller IS NOT NULL AND NOT EXISTS (SELECT 1 FROM business_work WHERE id=controller
        AND claimed_by=nullif(current_setting('sim_platform.dispatch_owner',true),'')::uuid AND
        (observed.phase NOT IN ('ACTIVE','SUCCEEDED') OR state IN ('ACTIVE','DISPATCHED')) FOR UPDATE) THEN
        RAISE EXCEPTION USING ERRCODE='P0409',MESSAGE='BUSINESS_WORK_FENCED';
    END IF;
    PERFORM sync_business_work(observed.lane,observed.source,observed.phase);
    RETURN NULL;
END $$;
CREATE TRIGGER queue_run AFTER INSERT OR UPDATE OF status ON sim_runs.runs FOR EACH ROW EXECUTE FUNCTION project_business_queue('run');
CREATE TRIGGER queue_generation AFTER INSERT OR UPDATE OF status ON generation_jobs FOR EACH ROW EXECUTE FUNCTION project_business_queue('generation');
CREATE TRIGGER queue_ext AFTER INSERT OR UPDATE OF payload ON sim_external_validations.jobs FOR EACH ROW EXECUTE FUNCTION project_business_queue('external-validation');
CREATE TRIGGER queue_models AFTER INSERT OR UPDATE OF payload ON sim_models.models FOR EACH ROW EXECUTE FUNCTION project_business_queue('qualification');
CREATE TRIGGER queue_acquisition AFTER INSERT OR UPDATE OF record ON sim_assets.acquisition_operations FOR EACH ROW EXECUTE FUNCTION project_business_queue('acquisition');
CREATE TRIGGER queue_composition AFTER INSERT OR UPDATE OF record ON sim_assets.composition_operations FOR EACH ROW EXECUTE FUNCTION project_business_queue('composition');
CREATE TRIGGER queue_batch AFTER INSERT OR UPDATE OF state ON sim_batches.batches FOR EACH ROW EXECUTE FUNCTION project_business_queue('batch');

-- Bring an active pre-upgrade installation under the same limit without rewriting its domain history.
DO $$
DECLARE source record; projection record;
BEGIN
    FOR source IN SELECT 'run' family,to_jsonb(r) item FROM sim_runs.runs r WHERE r.status IN ('queued','running')
        UNION ALL SELECT 'generation',to_jsonb(g) FROM generation_jobs g WHERE g.status IN ('queued','running')
        UNION ALL SELECT 'external-validation',to_jsonb(e) FROM sim_external_validations.jobs e
        UNION ALL SELECT 'qualification',to_jsonb(m) FROM sim_models.models m
        UNION ALL SELECT 'acquisition',to_jsonb(a) FROM sim_assets.acquisition_operations a
        UNION ALL SELECT 'composition',to_jsonb(c) FROM sim_assets.composition_operations c
        UNION ALL SELECT 'batch',to_jsonb(b) FROM sim_batches.batches b LOOP
        SELECT * INTO projection FROM business_projection(source.family,source.item);
        IF projection.phase IN ('QUEUED','ACTIVE') THEN
            PERFORM sync_business_work(projection.lane,projection.source,projection.phase,true);
        END IF;
    END LOOP;
END $$;
REVOKE ALL ON FUNCTION business_slots(text,integer,boolean),sync_business_work(text,text,text,boolean) FROM PUBLIC;

-- The original domain may expose cancellation immediately. Retain its physical cleanup obligation
-- until every linked attempt has independent termination evidence.
CREATE INDEX unclosed_business_cancel ON business_work(id) WHERE state='CANCELLING' AND source_cancelled;

REVOKE ALL ON FUNCTION release_input_reservation(uuid) FROM PUBLIC;
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON business_work
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE TRIGGER active_authority BEFORE INSERT OR UPDATE OR DELETE ON input_reservations
    FOR EACH STATEMENT EXECUTE FUNCTION guard_remote_authority();
CREATE INDEX nested_business_work ON business_work(parent_work_id) WHERE parent_work_id IS NOT NULL;

-- Use the same domain-writer lock order as the HTTP adapter before changing the
-- source record. A checkout already running on a worker has a separate run clock.
CREATE FUNCTION expire_business_source(candidate uuid) RETURNS boolean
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
        UPDATE sim_runs.runs SET status='failed',payload=(payload::jsonb || changes ||
            '{"status":"failed","phase":"queue_expired"}'::jsonb)::text WHERE id=item.source_id;
    WHEN 'generation' THEN
        SELECT convert_to((convert_from(contents,'UTF8')::jsonb || changes ||
            '{"status":"failed","stopped_reason":"QUEUE_DEADLINE"}'::jsonb)::text,'UTF8') INTO modified
            FROM domain_documents WHERE namespace='jobs' AND name=item.source_id || '.json' FOR UPDATE;
        UPDATE domain_documents SET contents=modified,sha256=encode(sha256(modified),'hex')
            WHERE namespace='jobs' AND name=item.source_id || '.json';
    WHEN 'batch' THEN
        UPDATE sim_batches.batches SET state=(state::jsonb ||
            '{"status":"BLOCKED","reason":"QUEUE_DEADLINE","active_since":null}'::jsonb)::text WHERE id=item.source_id;
    WHEN 'external-validation' THEN
        UPDATE sim_external_validations.jobs SET payload=(payload::jsonb || changes || '{"status":"FAILED"}'::jsonb)::text
            WHERE id=item.source_id;
    WHEN 'acquisition' THEN
        UPDATE sim_assets.acquisition_operations SET record=(record::jsonb || changes || '{"status":"FAILED"}'::jsonb)::text
            WHERE id=item.source_id;
        DELETE FROM sim_assets.external_references WHERE owner_kind='OFFICIAL_ACQUISITION' AND owner_id=item.source_id;
    WHEN 'composition' THEN
        UPDATE sim_assets.composition_operations SET record=(record::jsonb || changes || '{"status":"FAILED"}'::jsonb)::text
            WHERE id=item.source_id;
        DELETE FROM sim_assets.external_references WHERE owner_kind='DATASET_COMPOSITION' AND owner_id=item.source_id;
    ELSE
        UPDATE sim_models.models SET payload=(payload::jsonb || changes ||
            '{"status":"BLOCKED","validation_stage":"queue_expired","model_ready":false}'::jsonb)::text WHERE id=item.source_id;
    END CASE;
    RETURN true;
END $$;
REVOKE ALL ON FUNCTION expire_business_source(uuid) FROM PUBLIC;
