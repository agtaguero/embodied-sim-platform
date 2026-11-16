import asyncio
from types import SimpleNamespace

import pytest

from local_platform.app.lifespan import application_lifespan


def fixture(events, *, fail=False):
    def service(name):
        return SimpleNamespace(start=lambda: events.append(name + '.start'),
                               close=lambda: events.append(name + '.close'))
    manager = service('manager')
    manager._started = True
    manager.compute_lock = SimpleNamespace(begin_shutdown=lambda: events.append('admission.stop'))
    def close(release_owner):
        events.append(('manager.close', release_owner))
        if fail:
            raise RuntimeError('Native process still alive')
    manager.close = close
    cluster = service('cluster')
    cluster.close_after_manager = True
    return application_lifespan(manager, service('evaluation'), service('datasets'),
        service('resources'), service('data'), [cluster, service('models')])


def test_cluster_callbacks_remain_live_until_model_and_run_shutdown():
    events = []
    async def run():
        async with fixture(events)(None):
            events.append('serving')
    asyncio.run(run())
    assert events.index('models.close') < events.index(('manager.close', True)) < events.index('cluster.close')
    assert events.index('admission.stop') < events.index('models.close')
    assert events.index('cluster.close') < events.index('resources.close')


def test_unreclaimed_run_preserves_cluster_and_data_ownership():
    events = []
    async def run():
        async with fixture(events, fail=True)(None):
            pass
    with pytest.raises(RuntimeError, match='保留'):
        asyncio.run(run())
    assert 'cluster.close' not in events
    assert 'resources.close' not in events
    assert 'data.close' not in events
