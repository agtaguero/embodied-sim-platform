"""Read-only collection history fixtures; no model or native execution evidence."""
import json
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.model_control import digest
from local_platform.model_generation.api import mount_model_generation_api
from local_platform.model_generation.service import ModelGenerationService
from local_platform.server import Store


STATUSES = ('READY', 'RUNNING', 'CANCELLING', 'CANCELLED', 'COMPLETE', 'BUDGET_EXHAUSTED', 'BLOCKED')
URL = '/api/model-generation/plans'


@pytest.fixture
def history(tmp_path, monkeypatch):
    store = Store(tmp_path / 'history')
    manager = SimpleNamespace(store=store, directory=store.directory)
    evaluation = SimpleNamespace(bindings=SimpleNamespace(composed=None, repo=None, leases=None))
    service = ModelGenerationService(manager, evaluation, SimpleNamespace(), None)

    def unexpected(*args, **kwargs):
        pytest.fail('History must not discover, build, schedule or mutate collection plans')

    for name in ('options', '_build', 'preview', 'create_plan', 'execute_plan', 'resume', 'cancel', 'archive', 'start', '_tick'):
        monkeypatch.setattr(service, name, unexpected)
    evaluation.options = evaluation._build = unexpected
    manager.execute = manager.cancel = manager.terminate = unexpected
    app = FastAPI()
    mount_model_generation_api(app, service)
    with TestClient(app) as client:
        yield service, store, client
    assert service.thread is None
    service.close()
    store.db.close()


def saved_plan(history, identifier, *, name='采集计划', model_id='model-fixture', status='READY',
               archived=False, created_at='2026-11-01T12:00:00+00:00'):
    _, store, _ = history
    frozen = {'id':identifier, 'created_at':created_at, 'source_kind':'model_generation',
              'request':{'name':name, 'target_episodes':2, 'max_candidates':3, 'split':'TRAIN'},
              'model_id':model_id, 'planned_episodes':2, 'candidate_policy_seeds':[42,43,44],
              'local_concurrency':1, 'conditions':['fixture only'], 'official_benchmark_score':False,
              'resource_binding':{'instances':[{'source_family_id':'family-a'}, {'source_family_id':'family-a'},
                                                {'source_family_id':'family-b'}]},
              'execution':{'private':'runtime'}, '_members':[{'private':'binding'}]}
    frozen['plan_sha256'] = digest(frozen)
    state = {'status':status, 'archived':archived, 'elapsed_before_seconds':4.5, 'active_since':None,
             'reserved_storage_bytes':4096, 'reason':None}
    with store.lock, store.db:
        store.db.execute('INSERT INTO model_generation_plans VALUES(?,?,?,?,?,?)',
                         (identifier, created_at, json.dumps(frozen), json.dumps(state), None, digest(frozen['request'])))
    return frozen


def add_attempt(history, identifier):
    _, store, _ = history
    run, _ = store.create({'benchmark_id':'custom', 'task_id':'fixture'}, {}, None)
    store.update(run['id'], status='succeeded')
    attempt = {'id':'attempt-' + identifier, 'plan_id':identifier, 'ordinal':0, 'run_id':run['id'],
               'status':'PUBLISHED', 'outcome':'TASK_FAILURE', 'asset_version_id':'asset-version-fixture'}
    with store.lock, store.db:
        store.db.execute('INSERT INTO model_generation_attempts VALUES(?,?,?,?,?)',
                         (attempt['id'], identifier, 0, run['id'], json.dumps(attempt)))
    return attempt


def test_default_page_preserves_full_details_and_only_loads_selected_plans(history, monkeypatch):
    service, store, client = history
    for index in range(73):
        saved_plan(history, f'plan-{index:03}', archived=index == 72)
    add_attempt(history, 'plan-072')
    expected = service.get_plan('plan-072')
    before = list(store.db.iterdump())
    loaded = []
    original = service._load

    def load(identifier):
        loaded.append(identifier)
        return original(identifier)

    monkeypatch.setattr(service, '_load', load)
    response = client.get(URL)
    assert response.status_code == 200
    result = response.json()
    assert {key:value for key,value in result.items() if key != 'items'} == {
        'total':73, 'page':1, 'pages':2, 'page_size':50}
    assert loaded == [f'plan-{index:03}' for index in range(72, 22, -1)]
    assert result['items'][0] == expected
    assert expected['archived'] and expected['published_episodes'] == 1
    assert expected['outcomes'] == {'SUCCESS':0, 'TASK_FAILURE':1, 'EXECUTION_ERROR':0}
    assert expected['attempts'][0]['run_status'] == 'succeeded'
    assert expected['unique_source_families'] == 2 and expected['elapsed_seconds'] == 4.5
    assert not {'resource_binding', 'execution', '_members'} & expected.keys()
    assert list(store.db.iterdump()) == before


def test_all_pages_are_stable_with_equal_timestamps_and_clamp_at_last_page(history):
    _, store, client = history
    expected = []
    for index in range(73):
        expected.append(saved_plan(history, f'plan-{index:03}'))
    expected.append(saved_plan(history, 'z-oldest', created_at='2026-10-01T12:00:00+00:00'))
    expected.append(saved_plan(history, 'a-newest', created_at='2026-11-02T12:00:00+00:00'))
    expected_ids = [item['id'] for item in sorted(expected, key=lambda item:(item['created_at'], item['id']), reverse=True)]
    before = list(store.db.iterdump())
    actual = []
    for page in range(1, 8):
        result = client.get(URL, params={'page':page, 'page_size':11}).json()
        assert result['total'] == 75 and result['pages'] == 7 and result['page'] == page
        ids = [item['id'] for item in result['items']]
        assert ids == expected_ids[(page - 1) * 11:page * 11]
        assert client.get(URL, params={'page':page, 'page_size':11}).json() == result
        actual.extend(ids)
    assert actual == expected_ids and len(set(actual)) == 75
    last = client.get(URL, params={'page':10**30, 'page_size':11}).json()
    assert last['page'] == 7 and [item['id'] for item in last['items']] == expected_ids[66:]
    assert client.get(URL, params={'page_size':100}).json()['pages'] == 1
    assert list(store.db.iterdump()) == before


def test_filters_apply_to_entire_history_and_combine_before_paging(history):
    _, store, client = history
    for index in range(60):
        saved_plan(history, f'recent-{index:03}', name='Recent', created_at='2026-11-02T00:00:00+00:00')
    for status in STATUSES:
        for archived in (False, True):
            for index in range(3):
                saved_plan(history, f'old-{status}-{archived}-{index}', name='Rare collection',
                           status=status, archived=archived)
    before = list(store.db.iterdump())
    for status in STATUSES:
        all_archives = client.get(URL, params={'status':status, 'q':' rare COLLECTION '}).json()
        assert all_archives['total'] == 6
        for archived in (False, True):
            params = {'status':status, 'archived':str(archived).lower(), 'q':'Rare', 'page_size':2}
            first = client.get(URL, params=params).json()
            second = client.get(URL, params={**params, 'page':2}).json()
            assert first['total'] == second['total'] == 3
            assert first['pages'] == second['pages'] == 2
            items = first['items'] + second['items']
            assert len({item['id'] for item in items}) == 3
            assert all(item['status'] == status and item['archived'] is archived for item in items)
    assert client.get(URL, params={'archived':'true'}).json()['total'] == 21
    assert client.get(URL, params={'archived':'false'}).json()['total'] == 81
    assert client.get(URL, params={'q':'   '}).json()['total'] == 102
    assert list(store.db.iterdump()) == before


def test_search_matches_names_plan_ids_and_model_ids_as_literal_text(history):
    _, _, client = history
    saved_plan(history, 'id-only-needle', name="Literal %_' 采集", model_id='Pi05-Unique')
    saved_plan(history, 'ordinary', name='Literal abc 采集')
    for query in ('%', '_', "'", "%_'", 'ID-ONLY-NEEDLE', ' pi05-unique ', '采集'):
        result = client.get(URL, params={'q':query}).json()
        assert result['total'] == (2 if query == '采集' else 1)
        if query != '采集':
            assert result['items'][0]['id'] == 'id-only-needle'
    for query in ("' OR 1=1 --", 'x' * 200):
        result = client.get(URL, params={'q':query, 'page':99}).json()
        assert result == {'items':[], 'total':0, 'page':1, 'pages':1, 'page_size':50}


def test_empty_history_has_one_page(history):
    service, _, client = history
    expected = {'items':[], 'total':0, 'page':1, 'pages':1, 'page_size':50}
    assert service.list_plans() == expected
    assert client.get(URL, params={'page':100}).json() == expected


@pytest.mark.parametrize('params', [
    {'page':0}, {'page':-1}, {'page':'1.5'}, {'page_size':0}, {'page_size':101},
    {'page_size':'bad'}, {'status':'unknown'}, {'status':'ready'}, {'status':'all'},
    {'archived':'all'}, {'archived':''}, {'q':'x' * 201},
])
def test_invalid_pagination_is_rejected_without_reading_history(history, monkeypatch, params):
    service, _, client = history

    def unexpected(**kwargs):
        pytest.fail('Invalid query must fail before listing plans')

    monkeypatch.setattr(service, 'list_plans', unexpected)
    assert client.get(URL, params=params).status_code == 422


def test_summary_and_details_hold_one_store_read_lock(history, monkeypatch):
    service, store, client = history
    saved_plan(history, 'plan', status='READY')
    writer_ready, writer_finished = threading.Event(), threading.Event()
    original = service.get_plan

    def change_status():
        writer_ready.set()
        with store.lock, store.db:
            store.db.execute("UPDATE model_generation_plans SET state=json_set(state,'$.status','CANCELLED')")
        writer_finished.set()

    writer = threading.Thread(target=change_status)

    def get_during_write(identifier):
        writer.start()
        assert writer_ready.wait(timeout=2)
        # A different thread cannot acquire the lock between selection and detail.
        assert not writer_finished.wait(timeout=.05)
        return original(identifier)

    monkeypatch.setattr(service, 'get_plan', get_during_write)
    try:
        result = client.get(URL, params={'status':'READY'}).json()
    finally:
        writer.join(timeout=2)
    assert not writer.is_alive() and writer_finished.is_set()
    assert result['total'] == 1 and result['items'][0]['status'] == 'READY'
    assert original('plan')['status'] == 'CANCELLED'


def test_history_keeps_existing_digest_and_missing_run_errors(history):
    _, store, client = history
    saved_plan(history, 'older-corrupt')
    saved_plan(history, 'newer-valid', created_at='2026-11-02T00:00:00+00:00')
    with store.lock, store.db:
        store.db.execute("UPDATE model_generation_plans SET frozen=json_set(frozen,'$.request.name','changed') WHERE id='older-corrupt'")
    # An unselected frozen document is neither decoded nor validated.
    assert client.get(URL, params={'page_size':1}).status_code == 200
    assert client.get(URL, params={'page':2, 'page_size':1}).status_code == 409
    attempt = add_attempt(history, 'newer-valid')
    with store.lock, store.db:
        store.db.execute('DELETE FROM runs WHERE id=?', (attempt['run_id'],))
    assert client.get(URL, params={'page_size':1}).status_code == 404
