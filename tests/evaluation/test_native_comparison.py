"""Fabricated current-native ledgers; no models, assets or physics qualification."""
from copy import deepcopy
import hashlib
import importlib
import json
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation.comparison.service import EvaluationComparisonService
from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api
from local_platform.evaluation.comparison.reports import ComparisonReportStore
from local_platform.cluster_execution.artifact_store.domain_files import DomainFileTooLarge
from local_platform.execution_errors import ReplicaCacheStateError, VersionReadUnavailable
from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.evaluation.comparison.native import SOURCES, SCHEMAS, NATIVE_FIELDS, MODEL_FIELDS, INITIAL_EVIDENCE
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.runs.manager import Manager

SERVICES = {
    'libero': ('libero_execution', 'LiberoExecutionService', 'libero-vla-default.v1'),
    'robodojo': ('robodojo', 'RoboDojoExecutionService', 'robodojo-simulation42.v1'),
    'maniskill': ('maniskill_execution', 'ManiSkillExecutionService', 'maniskill-ppo-checkpoints.v1'),
    'simpler': ('simpler_execution', 'SimplerExecutionService', 'simpler-octo-bridge.v1'),
    'robotwin_serial': ('robotwin_serial', 'RoboTwinSerialService', 'robotwin-serial-native.v4'),
    'robocasa_serial': ('robocasa_serial', 'RoboCasaSerialService', 'robocasa-pretrain-default.v4'),
}


def seal(value):
    return {**value, 'sha256': digest(value)}


@pytest.fixture
def comparison_seeds():
    return [0]


@pytest.fixture(params=list(SERVICES))
def fixture(request, tmp_path, monkeypatch, comparison_seeds):
    namespace = request.param
    module_name, class_name, protocol_id = SERVICES[namespace]
    manager = Manager(tmp_path / 'data')
    plans = ProtocolPlanService(manager.directory)
    protocol = get_protocol(protocol_id)
    overrides = {'episodes': 2, 'eval_seeds': comparison_seeds}
    plan = plans.create({'name': 'Synthetic comparison source', 'selection': {'protocol_id': protocol_id,
        'expected_sha256': protocol['sha256'], 'configuration_ids': [protocol['configurations'][0]['id']], 'overrides': overrides}})
    module = importlib.import_module('local_platform.' + module_name + '.service')
    cls = getattr(module, class_name)
    extra = [SimpleNamespace()] if namespace in ('robotwin_serial', 'robocasa_serial') else []
    raw = cls(manager, plans, *extra, project=tmp_path)
    frozen = {key: {'fixture': True} for key in NATIVE_FIELDS[namespace]}
    if namespace == 'robocasa_serial':
        frozen['native'] = {str(seed): {'assets': {'assets_verified': True, 'content_digest': 'a' * 64}}
                            for seed in comparison_seeds}
    frozen.update({key: {'fixture': True} for key in MODEL_FIELDS[namespace]})
    if namespace == 'robodojo':
        frozen['checkpoints'] = {'0': {'model_id': 'robodojo-pi05-seed0', 'sha256': 'b' * 64,
                                       'train_config_name': 'native-seed-0'}}
        frozen['checkpoint_sha256'] = digest(frozen['checkpoints'])
    frozen.update(schema=SCHEMAS[namespace], model_id='model-A', model={'vla_key': 'oft-libero10'},
                  environments={'libero': {'fixture': True}})
    monkeypatch.setattr(raw, 'freeze', lambda *args: seal(deepcopy(frozen)))
    monkeypatch.setattr(raw, 'prepare_inputs', raw.freeze)
    lifecycle, _, wrapped = bind_evaluation_lifecycle(manager, plans, **{namespace + '_execution': raw})
    service = wrapped[namespace + '_execution']
    setattr(manager, namespace + '_execution', service)
    source = next(k for k, v in SOURCES.items() if v[0] == namespace)
    core = EvaluationComparisonService(manager.store, manager)
    reports = ComparisonReportStore(core, tmp_path / 'reports')
    app = FastAPI(); mount_evaluation_comparison_api(app, reports)
    payload = {'plan_id': plan['id']}
    if namespace in ('libero', 'robotwin_serial', 'robocasa_serial'): payload['model_id'] = 'model-A'

    def create():
        return service.create({**payload, 'name': 'Synthetic invocation label'})

    def attempt(execution, *, successes=(True, False), status='succeeded', missing_initial=False, resume=False, stream_index=0):
        stream = execution['streams'][stream_index]
        service.enqueue(execution['id'], stream['stream_id'], {}, resume=resume)
        run_id = manager.queue.get_nowait()
        value = raw._load(execution['id'])
        field = 'success_once' if namespace == 'maniskill' else 'success'
        initial = INITIAL_EVIDENCE[namespace]
        cases = [{'case_id': case_id, 'episode_index': index, field: success,
                  **({} if missing_initial else {initial: 'a' * 64 if initial.endswith('sha256') else index})}
                 for index, (case_id, success) in enumerate(zip(stream['case_ids'], successes))]
        if namespace == 'maniskill':
            for case in cases: case['success_at_end'] = False
        result = seal({'status': 'completed' if status == 'succeeded' else 'cancelled', 'cases': cases,
            'cleanup_complete': True, 'run_id': run_id, 'execution_id': value['id'], 'stream_id': stream['stream_id'],
            'plan_sha256': value['plan']['sha256'], 'preflight_sha256': value['preflight']['sha256']})
        with manager.store.db:
            manager.store.db.execute(f"UPDATE {namespace}_attempt_state SET phase='finished',result=?,sha256=? WHERE run_id=?",
                                    (json.dumps(result), result['sha256'], run_id))
        manager.store.update(run_id, status=status, result=result)
        return run_id, result

    manager.compute_lock.start()
    with TestClient(app) as client:
        yield SimpleNamespace(namespace=namespace, source=source, manager=manager, service=service, raw=raw,
                              core=core, reports=reports, create=create, attempt=attempt, frozen=frozen,
                              lifecycle=lifecycle, plan=plan, client=client)
    manager.compute_lock.close(); manager.store.db.close(); manager.models.db.close()


def test_native_sources_compare_and_export_exact_latest_results(fixture, monkeypatch):
    f = fixture
    left, right = f.create(), f.create()
    f.attempt(left, successes=(True, True)); f.attempt(right)
    monkeypatch.setattr(f.raw, 'freeze', lambda *args: pytest.fail('Comparison probed current native inputs'))
    monkeypatch.setattr(f.manager.models, 'model', lambda *args: pytest.fail('Comparison probed current model'))
    choice = f.client.get(f'/api/protocol-comparison-sources/native/{f.source}?limit=1').json()
    assert choice['total'] == 2 and len(choice['items']) == 1
    assert 'cases' not in choice['items'][0]
    assert choice['items'][0]['plan_name'] == 'Synthetic comparison source'
    assert choice['items'][0]['name'] == 'Synthetic invocation label'
    exact = f.client.get('/api/protocol-comparison-sources/executions/' + left['id'])
    assert exact.status_code == 200 and exact.json()['progress']['success_rate'] == 1
    report = f.core.compare([left['id'], right['id']])
    assert report['same_conditions'] and report['score_comparison_available']
    assert report['pairwise'][0]['success_rate_difference'] == .5
    assert not report['official_score_available']
    expected_metric = 'success_once' if f.namespace == 'maniskill' else 'success'
    assert report['executions'][0]['primary_metric'] == expected_metric
    response = f.client.post('/api/protocol-comparisons', json={'execution_ids': [left['id'], right['id']]})
    assert response.status_code == 200, response.text
    snapshot = response.json()
    cases = f.client.get(f"/api/protocol-comparisons/{snapshot['id']}/executions/{left['id']}/cases?limit=1").json()
    assert cases['total'] == 2 and cases['items'][0]['result']['success'] is True
    assert f.client.get(snapshot['download_url']).status_code == 200


def test_retries_never_join_successful_prefixes_and_keep_incomplete_denominator(fixture):
    f = fixture
    left, right = f.create(), f.create()
    first, _ = f.attempt(left, successes=(True,), status='cancelled')
    second, _ = f.attempt(left, successes=(False,), status='cancelled', resume=True)
    f.attempt(right, successes=(True, True))
    report = f.core.compare([left['id'], right['id']])
    value = report['executions'][0]
    assert not report['score_comparison_available'] and not value['results_complete']
    assert value['progress'] == {'completed_cases': 1, 'finished_cases': 2, 'successes': 0,
                                 'denominator': 2, 'coverage': .5, 'success_rate': None}
    assert [a['run_id'] for a in value['cases'][0]['attempts']] == [first, second]
    assert value['cases'][0]['run_id'] == second and value['cases'][1]['result'] is None


def test_missing_initial_conditions_and_active_cleanup_suppress_deltas(fixture):
    f = fixture
    left, right = f.create(), f.create()
    run_id, _ = f.attempt(left, missing_initial=True); f.attempt(right)
    report = f.core.compare([left['id'], right['id']])
    assert not report['conditions_complete'] and not report['score_comparison_available']
    assert any('初态证据' in issue for issue in report['executions'][0]['condition_issues'])
    f.manager._pending_execution_cleanup[run_id] = 'failed'
    try:
        assert not f.core.execution_choice(left['id'])['results_complete']
        assert not f.core.compare([left['id'], right['id']])['executions'][0]['results_complete']
    finally:
        f.manager._pending_execution_cleanup.pop(run_id)


def test_older_unreclaimed_remote_attempt_keeps_comparison_and_detail_incomplete(fixture, monkeypatch):
    f = fixture
    left, right = f.create(), f.create()
    first, _ = f.attempt(left, successes=(True,), status='cancelled')
    f.attempt(left, successes=(True, True), resume=True)
    f.attempt(right, successes=(True, True))
    assert f.core.execution_choice(left['id'])['results_complete']
    # The superseded attempt's Job has not completed verified reclamation.
    store = SimpleNamespace(unreclaimed_run_ids=lambda scope: {first} if scope == 'native' else set())
    monkeypatch.setattr(f.manager, 'cluster_execution', SimpleNamespace(executor=SimpleNamespace(store=store)), raising=False)
    detail = f.service.get(left['id'])
    assert not detail['results_complete'] and detail['streams'][0]['status'] == 'cleaning_up'
    choice = f.core.execution_choice(left['id'])
    assert choice['status'] == 'running' and not choice['results_complete']
    assert choice['progress']['success_rate'] is None
    report = f.core.compare([left['id'], right['id']])
    assert not report['executions'][0]['results_complete'] and not report['score_comparison_available']


def test_native_input_differences_and_deleted_execution_are_visible(fixture):
    f = fixture
    left = f.create(); f.attempt(left)
    f.frozen['implementation'] = {'fixture': 'changed'}
    right = f.create(); f.attempt(right)
    report = f.core.compare([left['id'], right['id']])
    assert not report['score_comparison_available']
    assert 'native_inputs_sha256' in {row['field'] for row in report['differences']}
    snapshot = f.reports.create([left['id'], right['id']])
    f.lifecycle.delete(f.namespace + '_execution', left['id'])
    assert f.core.current_choices(f.source)['total'] == 1
    with pytest.raises(HTTPException, match='已删除'):
        f.core.compare([left['id'], right['id']])
    assert f.reports.get(snapshot['id'])['id'] == snapshot['id']


def test_corrupted_result_identity_fails_before_snapshot_publication(fixture):
    f = fixture
    left, right = f.create(), f.create()
    run_id, result = f.attempt(left); f.attempt(right)
    result['cases'][0]['case_id'] = 'not-the-frozen-case'
    result = seal({k: v for k, v in result.items() if k != 'sha256'})
    with f.manager.store.db:
        f.manager.store.db.execute(f'UPDATE {f.namespace}_attempt_state SET result=?,sha256=? WHERE run_id=?',
                                  (json.dumps(result), result['sha256'], run_id))
    with pytest.raises(HTTPException, match='案例范围'):
        f.reports.create([left['id'], right['id']])


def test_checkpoint_identity_is_a_subject_not_an_environment_condition(fixture):
    f = fixture
    left = f.create(); f.attempt(left)
    f.frozen[MODEL_FIELDS[f.namespace][0]] = {'fixture': 'different checkpoint'}
    if f.namespace == 'libero': f.frozen['model']['vla_key'] = 'oft-libero10'
    if f.namespace == 'robodojo':
        f.frozen['checkpoints']['0']['sha256'] = 'c' * 64
        f.frozen['checkpoint_sha256'] = digest(f.frozen['checkpoints'])
    right = f.create(); f.attempt(right)
    report = f.core.compare([left['id'], right['id']])
    assert report['same_conditions'] and report['score_comparison_available']
    assert report['executions'][0]['model_identity'] != report['executions'][1]['model_identity']


def test_streamed_case_sink_failure_is_not_hidden_by_integrity_translation(fixture):
    f = fixture
    left, right = f.create(), f.create()
    def failed_sink(*args):
        raise OSError('synthetic report disk failure')
    with pytest.raises(OSError, match='synthetic report disk failure'):
        f.core.compare([left['id'], right['id']], case_sink=failed_sink)
    # The read snapshot closes; subsequent writes and report reads still work.
    f.attempt(left); f.attempt(right)
    assert f.core.compare([left['id'], right['id']])['score_comparison_available']


@pytest.mark.parametrize('fixture', ['robocasa_serial'], indirect=True)
def test_robocasa_manifest_only_or_missing_asset_proof_cannot_enable_scores(fixture):
    f = fixture
    f.frozen['native']['0']['assets']['assets_verified'] = False
    left, right = f.create(), f.create()
    f.attempt(left); f.attempt(right)
    report = f.core.compare([left['id'], right['id']])
    assert not report['conditions_complete'] and not report['score_comparison_available']
    assert '资产字节校验' in ' '.join(report['executions'][0]['condition_issues'])


@pytest.mark.parametrize('fixture', ['libero'], indirect=True)
def test_libero_model_implementations_are_subjects_but_shared_changes_block_deltas(fixture):
    f = fixture
    shared = 'local_platform/libero_execution/worker.py'
    for model, module, runtime in [('groot17-libero10', 'groot17', 'policy-groot17'), ('pi05-libero', 'pi05', 'policy-pi05')]:
        files = {shared: 'a' * 64, f'local_platform/vla/{module}.py': 'b' * 64,
                 f'config/runtime-specs/{runtime}/source.json': 'c' * 64}
        f.frozen.update(model={'vla_key': model}, implementation=files, admission={'weights_sha256': digest(model)})
        item = f.create()
        f.attempt(item)
        if module == 'groot17':
            left = item
    report = f.core.compare([left['id'], item['id']])
    assert report['score_comparison_available']
    a, b = report['executions']
    assert 'GR00T' in a['model_name'] and 'π0.5' in b['model_name'] and a['checkpoint_versions'] != b['checkpoint_versions']
    assert a['model_identity']['policy_implementation'] != b['model_identity']['policy_implementation']
    f.frozen['implementation'][shared] = 'e' * 64
    changed = f.create()
    f.attempt(changed)
    report = f.core.compare([left['id'], changed['id']])
    assert not report['score_comparison_available'] and 'native.implementation' in {d['field'] for d in report['differences']}


def publish_native_receipt(f, file, sealed, raw):
    data = json.dumps(raw).encode()
    file.write_bytes(data)
    sealed['artifacts'] = {'native_result': {'path': str(file), 'sha256': hashlib.sha256(data).hexdigest(),
                                             'size_bytes': len(data)}}
    sealed.pop('sha256')
    sealed['sha256'] = digest(sealed)
    with f.manager.store.db:
        f.manager.store.db.execute('UPDATE robocasa_serial_attempt_state SET result=?,sha256=? WHERE run_id=?',
                                   (json.dumps(sealed), sealed['sha256'], sealed['run_id']))


@pytest.fixture
def robocasa_receipts(fixture):
    f = fixture
    for seed in f.frozen['native'].values():
        seed['assets']['manifest_sha256'] = 'b' * 64
    f.frozen['binding']['identity_sha256'] = 'c' * 64
    old = f.create()
    for index, seed in enumerate(f.frozen['native'].values()):
        f.attempt(old, stream_index=index)
        del seed['assets']['assets_verified']
    f.frozen['asset_scope'] = 'pinned_manifest'
    new = f.create()
    ids = [old['id'], new['id']]
    receipts = {}
    for index, stream in enumerate(f.raw._load(new['id'])['streams']):
        run_id, sealed = f.attempt(new, stream_index=index)
        seed = str(stream['eval_seed'])
        invocation = {key: stream[key] for key in ('eval_seed', 'tasks', 'split')}
        assets = f.frozen['native'][seed]['assets']
        raw = {'schema': 'robocasa-native-sequence-result.v1', 'invocation': invocation,
               'model_identity': 'c' * 64, 'runtime_identities': {'assets': {**assets, 'assets_verified': True}}}
        file = f.manager.directory / 'runs' / run_id / 'native' / 'native-result.json'
        file.parent.mkdir(parents=True, exist_ok=True)
        receipts[seed] = file, sealed, raw
    assert not f.core.compare(ids)['score_comparison_available']
    for receipt in receipts.values():
        publish_native_receipt(f, *receipt)
    return ids, receipts


@pytest.mark.parametrize('fixture', ['robocasa_serial'], indirect=True)
def test_robocasa_completed_native_receipt_must_match_frozen_seed_manifest_and_bytes(fixture, robocasa_receipts):
    f = fixture
    ids, receipts = robocasa_receipts
    file, sealed, raw = receipts['0']
    report = f.core.compare(ids)
    assert report['score_comparison_available'] and report['executions'][1]['runtime_identity']['asset_proofs']['0']['source'] == 'native_result'
    data = file.read_bytes()
    file.write_bytes(data.replace(b'true', b'null'))
    assert not f.core.compare(ids)['score_comparison_available']
    for field, wrong in [('assets_verified', False), ('content_digest', 'f' * 64), ('manifest_sha256', 'f' * 64)]:
        actual = raw['runtime_identities']['assets']
        original = actual[field]
        actual[field] = wrong
        publish_native_receipt(f, file, sealed, raw)
        assert not f.core.compare(ids)['score_comparison_available']
        actual[field] = original
    raw['invocation']['eval_seed'] = 2
    publish_native_receipt(f, file, sealed, raw)
    assert not f.core.compare(ids)['score_comparison_available']


@pytest.mark.parametrize('fixture', ['robocasa_serial'], indirect=True)
@pytest.mark.parametrize('comparison_seeds', [[0, 1]])
def test_robocasa_retained_receipt_errors_preserve_other_seeds_or_allow_retry(fixture, robocasa_receipts, monkeypatch):
    f = fixture
    ids, receipts = robocasa_receipts
    report = f.core.compare(ids)
    proofs = report['executions'][1]['runtime_identity']['asset_proofs']
    assert report['score_comparison_available'] and set(proofs) == {'0', '1'}

    def hydrate(path, *, max_bytes):
        if path == receipts['1'][0] and failure is not None:
            raise failure
        return [path]

    monkeypatch.setattr(f.manager, 'domain_files', SimpleNamespace(hydrate=hydrate), raising=False)
    for failure in (DomainFileTooLarge(), ReplicaCacheStateError()):
        partial = f.core.compare(ids)
        assert not partial['score_comparison_available']
        assert partial['executions'][1]['runtime_identity']['asset_proofs'] == {'0': proofs['0']}
        assert any('种子 1' in issue for issue in partial['executions'][1]['condition_issues'])
    failure = VersionReadUnavailable()
    response = f.client.post('/api/protocol-comparisons', json={'execution_ids': ids})
    assert response.status_code == 503 and int(response.headers['Retry-After']) > 0
    failure = None
    retried = f.client.post('/api/protocol-comparisons', json={'execution_ids': ids})
    assert retried.status_code == 200 and retried.json()['score_comparison_available']


@pytest.mark.parametrize('fixture', ['robodojo'], indirect=True)
def test_robodojo_old_preflight_remains_readable(fixture):
    f = fixture
    f.frozen['schema'] = 'robodojo-preflight.v1'
    del f.frozen['checkpoints']
    f.frozen['checkpoint_sha256'] = 'b' * 64
    left = f.create(); f.attempt(left)
    right = f.create(); f.attempt(right)
    report = f.core.compare([left['id'], right['id']])
    assert report['same_conditions'] and report['score_comparison_available']


@pytest.mark.parametrize('fixture', ['robodojo'], indirect=True)
def test_robodojo_missing_seed_checkpoint_prevents_score_comparison(fixture):
    f = fixture
    f.frozen['checkpoints'] = {}
    f.frozen['checkpoint_sha256'] = digest({})
    left = f.create(); f.attempt(left)
    right = f.create(); f.attempt(right)
    report = f.core.compare([left['id'], right['id']])
    assert not report['score_comparison_available']


@pytest.mark.parametrize("fixture", ["robotwin_serial", "robocasa_serial"], indirect=True)
def test_serial_model_identity_survives_legacy_definitions_and_child_runs(fixture):
    from local_platform.native.serial_identity import SERIAL_CHECKPOINTS

    f = fixture
    value = f.create()
    checkpoint = SERIAL_CHECKPOINTS[f.namespace]
    assert (value["model_id"], value["model_ids"], value["checkpoint_id"]) == ("model-A", ["model-A"], checkpoint)
    run_id, _ = f.attempt(value)
    store = f.manager.store
    assert store.get(run_id)["model_id"] == "model-A"
    assert store.get(run_id)["checkpoint_id"] == checkpoint

    # Reconstruct the original, consistently bound on-disk format.
    definition = f.raw._load(value["id"])
    definition.pop("model_id")
    definition.pop("checkpoint_id")
    definition["model_ids"] = [checkpoint]
    child = store.get(run_id, private=True)
    child.pop("checkpoint_id")
    child.pop("model_ids", None)
    child.update(model_id=checkpoint, execution_binding={f"{f.namespace}_definition_sha256": digest(definition)})
    with store.lock, store.db:
        store.db.execute(f"UPDATE {f.namespace}_executions SET document=?,sha256=? WHERE id=?",
                         (json.dumps(definition), digest(definition), value["id"]))
        store.db.execute("UPDATE runs SET payload=? WHERE id=?", (json.dumps(child), run_id))
    for public in (f.service.get(value["id"]), store.get(run_id), store.list()[0], store.page(1, 20, "all", "")["items"][0]):
        assert (public["model_id"], public["model_ids"], public["checkpoint_id"]) == ("model-A", ["model-A"], checkpoint)
    from local_platform.evaluation.comparison.native import choice
    row = store.db.execute(f"SELECT * FROM {f.namespace}_executions WHERE id=?", (value["id"],)).fetchone()
    compared = choice(row, store.db, f.source)
    assert (compared["model_id"], compared["model_ids"], compared["checkpoint_id"]) == ("model-A", ["model-A"], checkpoint)
    assert f.raw._load(value["id"]) == definition
    assert store.get(run_id, private=True) == child


def test_native_list_matches_detail_across_attempt_and_deletion(fixture, monkeypatch):
    f = fixture
    value = f.create()
    run_id, _ = f.attempt(value)
    store = f.manager.store

    def check():
        detail = f.service.get(value["id"])
        detail.pop("streams")
        with monkeypatch.context() as patch:
            patch.setattr(f.raw, "get", lambda *args: pytest.fail("list decoded a detail"))
            rows = f.service.list(plan_id=f.plan["id"])["items"]
        assert rows == [detail]

    # Imported sealed results are verified and backfilled on demand.
    with store.db:
        store.db.execute(f"DELETE FROM {f.namespace}_list_definitions")
    check()
    assert store.db.execute(f"SELECT COUNT(*) FROM {f.namespace}_list_results").fetchone()[0] == 1
    f.manager.executing.add(run_id)
    try:
        check()
    finally:
        f.manager.executing.remove(run_id)
    f.manager.register_run_handler(f.source, f.service)
    f.lifecycle.delete(f.namespace + "_execution", value["id"])
    f.manager.delete(run_id)
    assert f.service.list()["items"] == []


@pytest.mark.parametrize("fixture", ["maniskill"], indirect=True)
def test_changed_result_invalidates_the_list_projection(fixture):
    f = fixture
    value = f.create()
    run_id, sealed = f.attempt(value)
    f.service.list()
    changed = {**sealed, "status": "cancelled"}
    with f.manager.store.db:
        f.manager.store.db.execute("UPDATE maniskill_attempt_state SET result=? WHERE run_id=?", (json.dumps(changed), run_id))
    with pytest.raises(HTTPException, match="结果摘要"):
        f.service.list()


@pytest.mark.parametrize("fixture", ["maniskill"], indirect=True)
def test_old_list_version_rebuilds_only_derived_rows(fixture):
    f = fixture
    value = f.create()
    run_id, _ = f.attempt(value)
    expected = f.service.list()
    db = f.manager.store.db
    with db:
        db.execute("DELETE FROM native_list_versions WHERE namespace=?", (f.namespace,))
        db.execute("UPDATE maniskill_list_definitions SET document='{}'")
        db.execute("UPDATE maniskill_list_results SET document='{}'")
    reopened = type(f.service)(f.lifecycle, f.raw, "maniskill_execution")
    assert reopened.list() == expected
    assert f.raw._load(value["id"])["id"] == value["id"]
    assert db.execute("SELECT count(*) FROM maniskill_list_results WHERE run_id=?", (run_id,)).fetchone()[0] == 1
    before = db.total_changes
    type(f.service)(f.lifecycle, f.raw, "maniskill_execution")
    assert db.total_changes == before
