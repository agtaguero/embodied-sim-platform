-- 0.5 incremental reference migration; NOT run against a PostgreSQL server here.
-- New catalog kind task-backend-bindings uses existing immutable catalog JSONB.
-- Apply after 001_initial.sql. Backfill existing rows under audited migration.
BEGIN;
ALTER TABLE runs ADD COLUMN selected_compatibility_profile_id text REFERENCES catalog_releases(release_id);
ALTER TABLE runs ADD CONSTRAINT generation_has_one_profile
 CHECK (kind <> 'GENERATION' OR selected_compatibility_profile_id IS NOT NULL) NOT VALID;
-- Existing 0.4 generation rows must be backfilled from their frozen request/plan,
-- never by looking up whichever runtime happens to be latest.
ALTER TABLE sessions ADD COLUMN runtime_bundle_release_id text REFERENCES catalog_releases(release_id);
ALTER TABLE sessions ADD COLUMN task_backend_binding_id text REFERENCES catalog_releases(release_id);
ALTER TABLE sessions ADD COLUMN frozen_binding_sha256 char(64);
ALTER TABLE sessions ADD CONSTRAINT session_has_frozen_runtime
 CHECK (runtime_bundle_release_id IS NOT NULL AND frozen_binding_sha256 IS NOT NULL) NOT VALID;
CREATE FUNCTION protect_selected_backend_v05() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME='runs' THEN
  IF OLD.selected_compatibility_profile_id IS NOT NULL AND
     NEW.selected_compatibility_profile_id IS DISTINCT FROM OLD.selected_compatibility_profile_id THEN
   RAISE EXCEPTION 'generation backend selection is immutable; create another run';
  END IF;
 ELSE
  IF NEW.compatibility_profile_id IS DISTINCT FROM OLD.compatibility_profile_id THEN
   RAISE EXCEPTION 'session profile is immutable; create another session';
  END IF;
  IF OLD.frozen_binding_sha256 IS NOT NULL AND
    (NEW.runtime_bundle_release_id IS DISTINCT FROM OLD.runtime_bundle_release_id OR
     NEW.task_backend_binding_id IS DISTINCT FROM OLD.task_backend_binding_id OR
     NEW.frozen_binding_sha256 IS DISTINCT FROM OLD.frozen_binding_sha256) THEN
   RAISE EXCEPTION 'session runtime/binding cannot change during recovery';
  END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER immutable_generation_backend BEFORE UPDATE ON runs
 FOR EACH ROW EXECUTE FUNCTION protect_selected_backend_v05();
CREATE TRIGGER immutable_session_backend BEFORE UPDATE ON sessions
 FOR EACH ROW EXECUTE FUNCTION protect_selected_backend_v05();
CREATE INDEX task_backend_binding_lookup ON catalog_releases
 ((payload->>'task_release_id'), (payload->>'backend')) WHERE kind='task-backend-bindings';
COMMIT;
-- After audited backfill only:
-- ALTER TABLE runs VALIDATE CONSTRAINT generation_has_one_profile;
-- ALTER TABLE sessions VALIDATE CONSTRAINT session_has_frozen_runtime;
-- Native-vs-portable semantic reference checks remain in shared admission code.
