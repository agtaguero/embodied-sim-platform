import threading
from types import SimpleNamespace

from local_platform.data_assets.dataset import atomic_json
from local_platform.generation_control.service import GenerationService


def test_pending_cloud_preflight_does_not_block_cancelling_active_generation(tmp_path, monkeypatch):
    profile = SimpleNamespace(image='image', sha256='profile-sha')
    cluster = SimpleNamespace(profile_for=lambda *a, **kw: profile)
    service = GenerationService(SimpleNamespace(directory=tmp_path, cluster_execution=cluster), lambda: {})
    atomic_json(service._resource('jobs', 'busy'), {'id': 'busy', 'status': 'running'})
    monkeypatch.setattr(service, 'log', lambda *a: None)
    entered, release, cancelled = threading.Event(), threading.Event(), threading.Event()
    plans, errors = [], []
    def inspect(_):
        entered.set()
        assert release.wait(5)
        return {'id': 'unit', 'task_id': 'unit', 'method': 'SCRIPT_PLANNER', 'available': True,
                'execution': {'python': '/image/python'}, 'cluster': {'route': 'generation.unit',
                    'image_digest': profile.image, 'profile_sha256': profile.sha256, 'worker_code_sha256': 'worker'}}
    monkeypatch.setattr(service, '_current_recipe', inspect)
    def freeze():
        try:
            plans.append(service.create_plan({'recipe_id': 'unit', 'target_episodes': 1, 'max_candidates': 1}))
        except BaseException as exc:
            errors.append(exc)
    def cancel():
        service.cancel('busy')
        cancelled.set()
    thread = threading.Thread(target=freeze)
    thread.start()
    try:
        assert entered.wait(2)
        cancellation = threading.Thread(target=cancel)
        cancellation.start()
        assert cancelled.wait(1), 'Pending image inspection held the lock required to cancel occupied resources'
        assert service.job('busy')['status'] == 'cancelled'
    finally:
        release.set()
        thread.join(5)
        if 'cancellation' in locals():
            cancellation.join(5)
    assert not errors and len(plans) == 1 and plans[0]['status'] == 'READY'
