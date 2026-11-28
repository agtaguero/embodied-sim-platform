"""Existing services use content-bound remote attempts, not arbitrary local paths."""
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

from local_platform.cluster_execution.artifacts import bundle_inputs, canonical, file_identity, seal_outputs
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.runner import RemoteWorkerRunner, stage_tree
from tests.cluster_execution.sealed_result import sealed_probe_result


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.rows = []

    def get(self, attempt_id):
        return next(row for row in self.rows if row['attempt_id'] == attempt_id)

    def list(self):
        return list(self.rows)

    def latest_for_run(self, scope, run_id):
        return max((row for row in self.rows if (row['scope'],row['run_id']) == (scope,run_id)),
                   key=lambda row: row['fencing_token'], default=None)

    def references_input_bundle(self, subdirectory, *, unreclaimed_only=False):
        return any(row["envelope"]["payload"].get("input_subdirectory") == subdirectory
                   and (not unreclaimed_only or not row["cleanup_complete"]) for row in self.rows)


@pytest.fixture
def remote(tmp_path):
    inputs, outputs = tmp_path / 'inputs', tmp_path / 'outputs'
    inputs.mkdir(); outputs.mkdir()
    config = SimpleNamespace(controller_input_root=str(inputs), controller_output_root=str(outputs), output_root='/outputs',
                             termination_seconds=30)
    store = Store()

    def submit(scope, run_id, **kwargs):
        attempt_id = 'attempt-' + str(len(store.rows) + 1)
        identity = dict(scope=scope, run_id=run_id, attempt_id=attempt_id, fencing_token=len(store.rows) + 1, pod_uid='pod-1')
        result = sealed_probe_result(config, identity)
        attempt = {**identity, 'state': 'succeeded', 'cleanup_complete': True, 'cancelled_at': None,
                   'result': result, 'envelope': {'requirements': {'ephemeral_storage_mib': 1}, 'payload': kwargs['payload']}}
        store.rows.append(attempt)
        return attempt

    executor = SimpleNamespace(configuration=config, store=store, submit=submit,
        resolve_profile=lambda route, handler: SimpleNamespace(id='trusted-profile'),
        wait=lambda attempt_id, **kwargs: store.get(attempt_id))
    runner = RemoteWorkerRunner(SimpleNamespace(executor=executor))
    return runner, store


@pytest.mark.parametrize("storage,phase,published,refresh,reuse", [
    ("fixed", "SUCCEEDED", True, False, True),
    ("fixed", "SUCCEEDED", True, True, False),
    ("fixed", "SUCCEEDED", False, False, False),
    ("fixed", "FAILED", False, False, False),
    ("mounted", "SUCCEEDED", True, False, False),
    ("external", "SUCCEEDED", True, False, False),
])
@pytest.mark.parametrize("kind", ["capture", "generation", "export", "unavailable_export", "missing_reader",
                                  "loop_reader", "incompatible_reader", "unreadable_export", "fenced_export", "denied_export"])
def test_display_checks_age_only_mutable_or_unpublished_results(remote, monkeypatch, storage, phase,
                                                                  published, refresh, reuse, kind):
    from dataclasses import replace
    from local_platform.cluster_execution.configuration import ClusterConfiguration, ClusterProfile, Volume
    from local_platform.cluster_execution.display_probes import DisplayProbes
    from local_platform.execution_capacity.resources import Resources

    runner, store = remote
    invocation = {"recipe_ids": ["portable.panda_push_cube.mujoco.capture.v1"]}
    scope, handler, route = kind + "_catalog", kind + ".catalog", kind + ".portable"
    broken = {"unreadable_export", "fenced_export", "denied_export"}
    if kind not in {"capture", "generation"}:
        scope, handler, route, invocation = "dataset_export_capabilities", "dataset.export_capabilities", "dataset_export", {}
        body = {"status": "succeeded", "cleanup_complete": True, "value": {"answer": 42},
                "lerobot_v3": {"available": kind == "export", "version": "0.4.4"}}
        if kind == "missing_reader":
            body["lerobot_v3"]["probe_outcome"] = "interpreter_missing"
        if kind == "incompatible_reader":
            body["lerobot_v3"]["probe_outcome"] = "reader_incompatible"
        if kind == "loop_reader":
            body["lerobot_v3"]["probe_outcome"] = "interpreter_symlink_loop"
        seal = sealed_probe_result
        monkeypatch.setattr(__name__ + ".sealed_probe_result", lambda config, identity:
                            seal(config, identity, output_files={"attempt-result.json": body}))
        reuse = reuse and kind not in broken and kind != "unavailable_export"
    handle = runner.begin(scope, "fixture", handler, invocation)
    attempt = handle.attempt
    profile = ClusterProfile(kind, "lab/" + kind + "@sha256:" + "a" * 64, (handler,),
                             Resources(1, 512, 0, 1024),
                             external_host={"config_path": "trusted/enrollment"} if storage == "external" else None)
    config = ClusterConfiguration("tests", "https://controller.tests.svc/internal/v1", {profile.id: profile},
                                  (Volume("materials", "materials", "/material"),) if storage == "mounted" else (),
                                  artifact_backend="s3")
    # The read-side ledger snapshot is injected. Ownership and the sealed bytes
    # are checked by the same runner used elsewhere in this software fixture.
    config = replace(config, controller_input_root=runner.configuration.controller_input_root,
                     controller_output_root=runner.configuration.controller_output_root)
    probes = DisplayProbes(runner.service)
    probes.runner.configuration = config
    monkeypatch.setattr(runner.executor, "resolve_profile", lambda route, handler: profile)
    attempt["envelope"].update(profile_sha256=profile.sha256, image_digest=profile.image, handler=handler)
    attempt["result_sha256"] = attempt["result"]["artifacts"]["manifest_sha256"]
    row = {"id": "old", "status": phase, "published": published, "current_attempt_id": attempt["attempt_id"],
           "stop_reason": None, "updated_at": "2024-01-01T00:00:00+00:00", "deadline": None}
    prefixes = []
    def latest(scope, prefix):
        prefixes.append(prefix)
        return row if prefix == prefixes[0] else None
    monkeypatch.setattr(probes, "_latest", latest)
    admitted = []
    def admit(scope, prefix, seen, handler, payload, selected, repair=False):
        admitted.append((scope, seen))
        row.update(id="new", status="QUEUED", current_attempt_id=None, published=False)
        return row
    monkeypatch.setattr(probes, "_admit", admit)
    args = (scope, handler, invocation)
    old_reads = []
    if kind in broken:
        def unreadable(*_args, **_kwargs):
            old_reads.append(True)
            if kind == "fenced_export":
                raise AttemptFenced("fixture no longer has a verified completion")
            if kind == "denied_export":
                errors = pytest.importorskip("botocore.exceptions")
                raise errors.ClientError({"Error": {"Code": "AccessDenied"},
                    "ResponseMetadata": {"HTTPStatusCode": 403}}, "GetObject")
            raise OSError("temporary object read failure")
        monkeypatch.setattr(probes.runner, "verify", unreadable)
    if kind in {"denied_export", "unreadable_export"} and storage == "fixed" and phase == "SUCCEEDED" and published and not refresh:
        for _ in range(2):
            info, result = probes.observe(*args, route=route, start=True, max_age=60)
            assert result is None and not admitted and info["task_id"] == "old"
            assert ("权限" if kind == "denied_export" else "暂时") in info["error"]
            assert not info["refreshing"] and not info["checked_at"]
        return
    info, result = probes.observe(*args, route=route, start=True, refresh=refresh, max_age=60)
    if kind in broken and refresh:
        assert not old_reads
    if reuse:
        assert not admitted and info["task_id"] == "old" and not info["stale"]
        assert result["value"] == {"answer": 42}
        if kind == "generation":
            from local_platform.generation_control.cluster_catalog import ClusterCatalogReader

            reader = ClusterCatalogReader(SimpleNamespace(stop=threading.Event()))
            cluster = SimpleNamespace(display_probes=probes, executor=SimpleNamespace(configuration=config))
            with pytest.raises(AttemptFenced):
                with reader._group_result(cluster, profile, route, invocation, False) as (sealed, reused_at, handle):
                    assert handle.attempt_id == attempt["attempt_id"]
                    assert sealed["value"] == {"answer": 42}
                    assert reused_at.isoformat() == row["updated_at"]
                    attempt["cancelled_at"] = "2024-01-01T00:00:05+00:00"
            attempt["cancelled_at"] = None
        probes.runner.configuration = replace(config, runtime_root="/changed-runtime")
        assert probes.observe(*args, route=route, max_age=60) == ({}, None)
        probes.runner.configuration = config
        attempt["cancelled_at"] = "2024-01-01T00:00:05+00:00"
        if handler == "dataset.export_capabilities":
            for max_age in (None, 60):
                info, result = probes.observe(*args, route=route, start=False, max_age=max_age)
                assert info["error"] and info["task_id"] == "old" and result is None and not admitted
            info, result = probes.observe(*args, route=route, start=True)
            assert result is None and info["task_id"] == "new" and info["refreshing"] and admitted == [(scope, "old")]
            info, result = probes.observe(*args, route=route, start=True, max_age=60)
            assert result is None and info["task_id"] == "new" and admitted == [(scope, "old")]
        else:
            with pytest.raises(AttemptFenced):
                probes.observe(*args, route=route, start=False, max_age=60)
            with pytest.raises(AttemptFenced):
                probes.observe(*args, route=route, start=True, max_age=60)
    else:
        assert admitted == [(scope, "old")] and info["refreshing"] and result is None


def test_runner_freezes_inputs_and_verifies_all_artifacts_before_publishing(remote, tmp_path, monkeypatch):
    runner, store = remote
    source = tmp_path / 'source'
    source.write_text('verified input')
    def wait(attempt_id, **kwargs):
        attempt = store.get(attempt_id)
        payload = attempt["envelope"]["payload"]
        root = Path(runner.configuration.controller_input_root) / payload["input_subdirectory"]
        manifest, files = bundle_inputs(payload, root)
        assert manifest["files"] == [{"path": "model.xml", **file_identity(source)}]
        assert (files / "model.xml").read_bytes() == source.read_bytes()
        return attempt

    monkeypatch.setattr(runner.executor, "wait", wait)
    result = runner.run('inspection', 'request-1', 'cli.resource_inspection',
                        {'request': {'entrypoint': {'$input': 'model.xml'}}}, inputs={'model.xml': source})
    payload = store.rows[0]['envelope']['payload']
    staged = Path(runner.configuration.controller_input_root) / payload['input_subdirectory']
    assert not staged.exists()
    assert source.read_text() == 'verified input'
    assert result.result['value'] == {'answer': 42}
    assert result.json('result.json') == {'answer': 42}
    destination = tmp_path / 'published' / 'result.json'
    result.copy_file('result.json', destination)
    assert destination.read_text() == '{"answer":42}'
    destination.write_text('existing unrelated content')
    with pytest.raises(ValueError, match='different'):
        result.copy_file('result.json', destination)


def test_changed_artifact_or_published_path_is_rejected(remote):
    runner, store = remote
    handle = runner.begin('inspection', 'request-1', 'cli.resource_inspection', {'request': {}})
    verified = handle.wait()
    (verified.directory / 'result.json').write_text('{}')
    with pytest.raises(ValueError, match='content'):
        handle.wait()
    store.rows[0]['result']['output_directory'] = '/outputs/another-attempt'
    with pytest.raises(ValueError, match='path'):
        handle.wait()


def test_stage_cleanup_error_releases_the_verified_pin_before_return(remote, tmp_path, monkeypatch):
    import fcntl
    from local_platform.cluster_execution.runner import RemoteHandle

    runner, _ = remote
    verify = runner.verify
    retained = []
    lock = tmp_path / "verified-revision"

    def hold_verified_pin(handle, attempt, **options):
        result = verify(handle, attempt, **options)
        result._cache_pin = lock.open("a+b")
        fcntl.flock(result._cache_pin, fcntl.LOCK_SH)
        retained.append(result)
        return result

    def unavailable(_handle):
        raise OSError("stage cleanup unavailable")

    monkeypatch.setattr(runner, "verify", hold_verified_pin)
    monkeypatch.setattr(RemoteHandle, "cleanup_inputs", unavailable)
    with pytest.raises(OSError, match="stage cleanup unavailable"):
        runner.run("inspection", "held-revision", "cli.resource_inspection", {"request": {}})
    assert len(retained) == 1
    try:
        with lock.open("ab") as evictor:
            fcntl.flock(evictor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        retained[0].close()


@pytest.mark.parametrize("phase", ["before_read", "in_progress", "finished"])
def test_download_releases_revision_even_if_client_disconnects_before_read(remote, tmp_path, phase):
    import fcntl

    runner, _ = remote
    result = runner.run("inspection", "download", "cli.resource_inspection", {"request": {}})
    lock = tmp_path / "download-revision"
    result._cache_pin = lock.open("ab")
    fcntl.flock(result._cache_pin, fcntl.LOCK_SH)
    stream = result.chunks("result.json")
    try:
        with lock.open("ab") as evictor:
            if phase != "before_read":
                assert next(stream) == b'{"answer":42}'
                with pytest.raises(BlockingIOError):
                    fcntl.flock(evictor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if phase == "finished":
                assert list(stream) == []
            else:
                stream.close()
            fcntl.flock(evictor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        stream.close()
        result.close()


def test_fixed_model_preflight_reuse_verifies_seal_current_owner_and_qualification(remote, monkeypatch):
    from local_platform.cluster_execution.artifacts import digest
    from local_platform.resource_evaluation import cluster as evaluation

    runner, store = remote
    profile = SimpleNamespace(id='example', image='local/fixture@sha256:'+'b'*64, sha256='a'*64)
    target = {'profile_id': profile.id, 'profile_sha256': profile.sha256, 'image_digest': profile.image}
    model = {'manifest_sha256': 'e'*64, 'weights_sha256': 'c'*64}
    proof = {'model': model,'qualification_sha256': 'd'*64}
    body = {'status':'succeeded','cleanup_complete': True,'execution': {'cluster': target},
            'policy': {'model_id':'fixed','model_manifest_sha256':model['manifest_sha256'],
                       'weights_sha256':model['weights_sha256']}}
    seal = sealed_probe_result
    def finish(config, identity):
        return seal(config, identity, output_files={'attempt-result.json':body})
    monkeypatch.setattr(__name__+'.sealed_probe_result', finish)
    original = evaluation.PREFLIGHT_SCOPE
    handle = runner.begin(original, 'frozen-plan', evaluation.PREFLIGHT, {})
    row = store.rows[0]
    row['envelope'].update(handler=evaluation.PREFLIGHT, profile_sha256=profile.sha256, image_digest=profile.image)
    row['result_sha256']=digest(row['result'])
    receipt={'attempt_id':handle.attempt_id,'result_sha256':row['result_sha256'],'qualification_sha256':proof['qualification_sha256']}
    cluster=runner.service
    assert evaluation._sealed_preflight(cluster,'fixed',profile,proof,receipt)==(body['execution'],body['policy'],receipt)
    with pytest.raises(AttemptFenced,match='qualification'):
        evaluation._sealed_preflight(cluster,'fixed',profile,{**proof,'qualification_sha256':'f'*64},receipt)
    with pytest.raises(AttemptFenced,match='model inputs'):
        evaluation._sealed_preflight(cluster,'other',profile,proof,receipt)
    store.rows.append({**row,'attempt_id':'later','fencing_token':2})
    with pytest.raises(AttemptFenced,match='superseded'):
        evaluation._sealed_preflight(cluster,'fixed',profile,proof,receipt)
    store.rows.pop()
    with handle.wait() as result:
        (result.directory/'result.json').write_bytes(b'changed')
    with pytest.raises(ValueError,match='content'):
        evaluation._sealed_preflight(cluster,'fixed',profile,proof,receipt)


def test_superseded_attempt_cannot_promote_a_previous_result(remote, tmp_path):
    runner, store = remote
    result = runner.run('inspection', 'request-1', 'cli.resource_inspection', {'request': {}})
    store.rows.append({**store.rows[0], 'attempt_id': 'new-attempt', 'fencing_token': 2})
    with pytest.raises(AttemptFenced, match='superseded'):
        result.copy_file('result.json', tmp_path / 'must-not-publish')
    assert not (tmp_path / 'must-not-publish').exists()


def test_inputs_cannot_copy_symlinks_and_pre_submission_failure_cleans_its_bundle(remote, tmp_path):
    runner, _ = remote
    tree = tmp_path / 'tree'
    tree.mkdir()
    (tree / 'payload').write_text('data')
    (tree / 'link').symlink_to(tree / 'payload')
    with pytest.raises(ValueError, match='symbolic'):
        stage_tree(tree)
    with pytest.raises(ValueError, match='symbolic'):
        runner.begin('inspection', 'request-1', 'cli.resource_inspection', {'request': {}}, inputs={'link': tree / 'link'})
    assert list((Path(runner.configuration.controller_input_root) / 'bundles').iterdir()) == []


def test_failed_reaped_attempt_exposes_only_verified_checkpoint_for_recovery(remote, tmp_path):
    runner, store = remote
    handle = runner.begin('official_acquisition', 'operation-1', 'cli.data_acquisition', {'request': {}})
    before = handle.wait()
    row = store.rows[0]
    row['state'] = 'failed'
    value = {'status': 'failed', 'cleanup_complete': True, 'error': 'download interrupted'}
    (before.directory / 'attempt-result.json').write_bytes(canonical(value))
    (before.directory / 'artifact-manifest.json').unlink()
    identity = {key: row[key] for key in ('scope', 'run_id', 'attempt_id', 'fencing_token', 'pod_uid')}
    manifest = seal_outputs(before.directory, identity, max_bytes=1024**2)
    (before.directory / 'artifact-manifest.json').write_bytes(canonical(manifest))
    row['result'].update(status='failed', result_file={'path': 'attempt-result.json', **file_identity(before.directory / 'attempt-result.json')},
        artifacts={'schema': 'sim-platform-artifact-reference.v1', 'path': 'artifact-manifest.json',
                   **file_identity(before.directory / 'artifact-manifest.json'), 'manifest_sha256': manifest['sha256'],
                   'file_count': len(manifest['files'])})
    from local_platform.cluster_execution.models import ClusterExecutionError
    with pytest.raises(ClusterExecutionError):
        handle.wait()
    checkpoint = handle.wait(allow_failure=True)
    assert checkpoint.result['status'] == 'failed'
    checkpoint.copy_file('result.json', tmp_path / 'checkpoint.json')
    row['cleanup_complete'] = False
    with pytest.raises(AttemptFenced):
        checkpoint.copy_file('result.json', tmp_path / 'must-not-copy')


def test_existing_inspection_and_resource_workers_route_without_local_subprocess(remote, tmp_path, monkeypatch):
    from local_platform.cluster_execution.runner import RemoteCoordinationLease
    from local_platform.asset_inspection.service import AssetInspectionService
    from local_platform.resource_execution.service import ResourceExecutionService
    runner, store = remote
    cluster = SimpleNamespace(executor=runner.executor)
    capacity = SimpleNamespace(cluster_execution=cluster, assert_owner=lambda: None)
    lease = RemoteCoordinationLease(capacity, 'asset_inspection', 'inspection-1')
    scratch = tmp_path / 'scratch'
    package = scratch / 'files'
    package.mkdir(parents=True)
    (package / 'model.xml').write_text('<mujoco/>')
    instance = SimpleNamespace(_assert_execution=lambda: lease, worker_module='local_platform.asset_inspection.worker')
    monkeypatch.setattr('subprocess.Popen', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('local subprocess bypass')))
    assert AssetInspectionService._run_worker(instance, {'entrypoint': str(package / 'model.xml'), 'steps': 1}, scratch) == {'answer': 42}
    invocation = store.rows[0]['envelope']['payload']['invocation']
    assert invocation['request']['entrypoint'] == {'$input': 'files/model.xml'}
    lease.release()
    lease = RemoteCoordinationLease(capacity, 'resource_trial', 'trial-1')
    instance = SimpleNamespace(_assert_execution=lambda: lease)
    assert ResourceExecutionService._run_worker(instance, {'operation': 'sample', 'seed': 1}) == {'answer': 42}
    lease.release()


def test_only_uncancelled_sealed_inspection_failure_can_finalize_a_failed_report(remote, tmp_path, monkeypatch):
    from fastapi import HTTPException
    from local_platform.asset_inspection.service import AssetInspectionService
    from local_platform.cluster_execution.runner import RemoteCoordinationLease

    runner, store = remote
    def submit(scope, run_id, **kwargs):
        row = dict(scope=scope, run_id=run_id, attempt_id='failed-child', fencing_token=1, pod_uid='test-pod',
                   state='failed', cleanup_complete=True, cancelled_at=None,
                   envelope={'requirements': {'ephemeral_storage_mib': 1}, 'payload': kwargs['payload']})
        row['result'] = sealed_probe_result(runner.configuration, row, status='failed',
            output_files={'result.json': {'engine_load': {'status': 'failed', 'diagnosis': 'Cannot load staged model'}}})
        store.rows.append(row)
        return row
    monkeypatch.setattr(runner.executor, 'submit', submit)
    capacity = SimpleNamespace(cluster_execution=runner.service, assert_owner=lambda: None)
    lease = RemoteCoordinationLease(capacity, 'asset_inspection', 'inspection-failed')
    package = tmp_path / 'scratch' / 'files'
    package.mkdir(parents=True)
    (package / 'model.xml').write_text('<mujoco/>')
    service = SimpleNamespace(_assert_execution=lambda: lease, worker_module='local_platform.asset_inspection.worker')
    with pytest.raises(HTTPException, match='Cannot load staged model'):
        AssetInspectionService._run_worker(service, {'entrypoint': str(package / 'model.xml'), 'steps': 1}, package.parent)
    with pytest.raises(AttemptFenced):
        lease.assert_current()
    lease.assert_current(failed_report=True)
    row = store.rows[0]
    row['cancelled_at'] = '2026-01-01T00:00:00Z'
    with pytest.raises(AttemptFenced):
        lease.assert_current(failed_report=True)
    row['cancelled_at'] = None
    store.rows.append({**row, 'attempt_id': 'replacement-child', 'fencing_token': 2})
    with pytest.raises(AttemptFenced, match='superseded'):
        lease.assert_current(failed_report=True)


def test_selected_model_profile_bypasses_default_route_but_is_bound_to_trusted_registry(remote):
    from dataclasses import replace
    from local_platform.cluster_execution.configuration import ClusterProfile
    from local_platform.execution_capacity.resources import Resources
    runner, _ = remote
    selected = ClusterProfile('qualified-model', 'image@sha256:' + 'a' * 64,
                              ('cli.resource_inspection',), Resources(1, 512, 0, 1024))
    runner.configuration.profiles = {selected.id: selected}
    calls = []
    submit = runner.executor.submit
    def recording(*a, **kw):
        calls.append(kw['profile_id'])
        return submit(*a, **kw)
    runner.executor.submit = recording
    runner.executor.resolve_profile = lambda *a: pytest.fail('Selected model cannot be redirected by the generic fallback')
    runner.run('inspection', 'qualified', 'cli.resource_inspection', {}, profile=selected)
    assert calls == [selected.id]
    with pytest.raises(ValueError, match='trusted model'):
        runner.begin('inspection', 'forged', 'cli.resource_inspection', {}, profile={'id': selected.id})
    runner.configuration.profiles[selected.id] = replace(selected, resources=Resources(1, 1024, 0, 1024))
    with pytest.raises(AttemptFenced, match='profile changed'):
        runner.begin('inspection', 'stale', 'cli.resource_inspection', {}, profile=selected)


def test_existing_publication_checks_all_bytes_and_missing_files(remote, tmp_path):
    runner, _ = remote
    result = runner.run('inspection', 'tree', 'cli.resource_inspection', {})
    directory = result.copy_tree('.', tmp_path / 'published')
    result.verify_tree('.', directory)
    (directory / 'result.json').write_text('changed bytes')
    with pytest.raises(ValueError, match='bytes differ'):
        result.verify_tree('.', directory)
    (directory / 'result.json').unlink()
    with pytest.raises(ValueError, match='inventory differs'):
        result.verify_tree('.', directory)


@pytest.mark.parametrize('cleanup_complete', [True, False])
def test_sync_runner_cleans_only_durably_reclaimed_inputs_after_wait_failure(remote, cleanup_complete):
    runner, store = remote
    def interrupted(attempt_id, **kwargs):
        store.get(attempt_id)['cleanup_complete'] = cleanup_complete
        raise TimeoutError('remote wait timed out')
    runner.executor.wait = interrupted
    cancelled = []
    runner.executor.cancel = cancelled.append
    with pytest.raises(TimeoutError):
        runner.run('inspection', 'interrupted', 'cli.resource_inspection', {}, inputs={'source.txt': b'input'})
    assert cancelled == ['attempt-1']
    payload = store.rows[0]['envelope']['payload']
    staged = Path(runner.configuration.controller_input_root) / payload['input_subdirectory']
    assert staged.exists() is not cleanup_complete
    assert (Path(runner.configuration.controller_output_root) / 'attempts').exists()


def test_capture_freeze_reuses_only_matching_sealed_bytes(remote, monkeypatch):
    from contextlib import nullcontext
    from local_platform.cluster_execution import recipe_freeze
    from local_platform.cluster_execution.artifacts import digest

    runner, store = remote
    recipe_id = "portable.panda_push_cube.mujoco.capture.v1"
    profile = SimpleNamespace(id="capture", image="local/fixture@sha256:" + "b" * 64, sha256="c" * 64)
    body = {"status": "succeeded", "cleanup_complete": True, "recipe": {"id": recipe_id, "available": True}}
    original_seal = sealed_probe_result
    monkeypatch.setattr(__name__ + ".sealed_probe_result", lambda config, identity:
                        original_seal(config, identity, output_files={"attempt-result.json": body}))
    original_submit = runner.executor.submit
    def submit(scope, run_id, **kwargs):
        row = original_submit(scope, run_id, **kwargs)
        row["envelope"].update(handler="capture.freeze", profile_sha256=profile.sha256, image_digest=profile.image)
        row["result_sha256"] = digest(row["result"])
        return row
    monkeypatch.setattr(runner.executor, "submit", submit)
    target = "a" * 64
    class Published:
        prior = None
        def execute(self, sql, args):
            if sql.lstrip().startswith("SELECT"):
                assert args == (target, "capture_freeze")
                return SimpleNamespace(fetchone=lambda: self.prior)
            assert sql.lstrip().startswith("INSERT") and args[0] == target
            self.prior = args[1:]
    published = Published()
    monkeypatch.setattr(recipe_freeze, "target_lock", lambda ledger, key: nullcontext(published))
    monkeypatch.setattr(runner.configuration, "immutable_input_identity", lambda _: target, raising=False)
    def check(run_id, selected=recipe_id):
        return recipe_freeze.recipe_freeze(runner, store, "capture", run_id, selected, "capture.portable",
                                           profile, lambda: False, target=target)
    with check("first-session") as first:
        first_id = first.attempt["attempt_id"]
    with check("second-session") as second:
        assert second.attempt["attempt_id"] == first_id and second.result["recipe"]["available"]
        directory = second.directory
    assert len(store.rows) == 1
    with pytest.raises(AttemptFenced, match="配方"):
        with check("wrong-recipe", "changed.capture.v1"):
            pytest.fail("Wrong recipe reused its receipt")
    store.rows.append({**store.rows[0], "attempt_id": "superseded", "fencing_token": 2})
    with pytest.raises(AttemptFenced, match="superseded"):
        with check("old-attempt"):
            pytest.fail("Superseded attempt was accepted")
    store.rows.pop()
    (directory / "result.json").write_bytes(b"changed")
    with pytest.raises(ValueError, match="content"):
        with check("tampered"):
            pytest.fail("Changed sealed bytes were accepted")
    monkeypatch.setattr(runner.configuration, "immutable_input_identity", lambda _: None)
    with check("mutable-input") as fresh:
        assert fresh.attempt["attempt_id"] != first_id
    assert len(store.rows) == 2
