"""Read an image-owned recipe freeze from its published attempt or execute it."""
from contextlib import contextmanager, nullcontext

from local_platform.execution_errors import AttemptFenced
from local_platform.persistence.controller_lease import check_write
from local_platform.persistence.postgres import connect
from local_platform.native.content import digest

from .runner import RemoteHandle


@contextmanager
def target_lock(store, target):
    # A long native check owns only its exact target on a dedicated connection.
    term = getattr(store.db, "controller_term", None)
    with connect(store.database.credential, controller_term=term) as db, db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,7342))", (target,))
        yield db


@contextmanager
def recipe_freeze(runner, store, kind, run_id, recipe_id, route, profile, cancelled, *, target=None):
    required = {"generation": "dependencies_ready", "capture": "available"}[kind]
    scope = kind + "_freeze"
    handler = kind + ".freeze"
    invocation = {"recipe_id": recipe_id}
    fixed = runner.configuration.immutable_input_identity(profile) if store is not None else None
    if fixed is not None and target is None:
        target = digest([handler, recipe_id, route, fixed])
    with target_lock(store, target) if fixed is not None else nullcontext() as db:
        saved = None
        if db is not None:
            saved = db.execute(
                """SELECT c.attempt_id,c.result_sha FROM generation_preflight_cache c
                JOIN tasks t ON t.current_attempt_id=c.attempt_id
                WHERE c.identity_sha=%s AND t.project_id='default' AND t.scope=%s
                AND t.status='SUCCEEDED' AND t.desired_state='RUN' AND EXISTS(
                   SELECT 1 FROM publications p WHERE p.task_id=t.id AND p.attempt_id=c.attempt_id
                   AND p.result_slot='execution-output')""", (target, scope)
            ).fetchone()
        if saved:
            attempt = store.get(saved[0])
            envelope = attempt["envelope"]
            if (attempt["scope"] != scope or attempt["result_sha256"] != saved[1]
                    or envelope["profile_sha256"] != profile.sha256 or envelope["image_digest"] != profile.image
                    or envelope["handler"] != handler or envelope["payload"]["invocation"] != invocation):
                raise AttemptFenced("封存的原生校验证据与当前配方、镜像或资源配置不一致")
            result = runner.verify(RemoteHandle(runner, attempt), attempt)
        else:
            result = runner.run(scope, run_id, handler, invocation, route=route, cancelled=cancelled)
        with result as checked:
            yield checked
            if db is not None and not saved and checked.result["recipe"].get(required) is True:
                check_write(db)
                db.execute(
                    """INSERT INTO generation_preflight_cache(identity_sha,attempt_id,result_sha)
                    VALUES(%s,%s,%s) ON CONFLICT(identity_sha) DO UPDATE SET
                    attempt_id=excluded.attempt_id,result_sha=excluded.result_sha""",
                    (target, checked.attempt["attempt_id"], checked.attempt["result_sha256"])
                )
