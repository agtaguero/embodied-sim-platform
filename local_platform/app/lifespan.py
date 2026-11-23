"""Preserve startup, shutdown and ownership fencing order."""
from __future__ import annotations

from contextlib import asynccontextmanager


def application_lifespan(manager, resource_evaluation, dataset_assets, resources, data_assets, services):
    @asynccontextmanager
    async def lifespan(app):
        started = []
        try:
            manager.start()
            resource_evaluation.start()
            dataset_assets.start()
            for service in services:
                started.append(service)
                service.start()
            yield
        finally:
            errors = []
            if manager._started:
                manager.compute_lock.begin_shutdown()
            deferred = []
            for service in reversed(started):
                if getattr(service, 'close_after_manager', False):
                    deferred.append(service)
                    continue
                try:
                    service.close()
                except BaseException as exc:
                    errors.append(exc)
            try:
                manager.close(release_owner=not errors)
            except BaseException as exc:
                errors.append(exc)
            if errors:
                # A live publication thread may have no child process left to
                # inherit the owner FD. Keep our FD and databases until that
                # thread can be reaped; never permit a concurrent recovery.
                raise RuntimeError("服务收尾未完成，已停止接单并保留控制面与数据所有权") from errors[0]
            # Remote callbacks and reconciliation remain available until every
            # run/model dispatcher has finished cancelling or publishing.
            for service in deferred:
                service.close()
            try:
                resources.close()
            finally:
                data_assets.close()
            domain_resources = getattr(getattr(app, "state", None), "domain_resources", None)
            if domain_resources is not None:
                domain_resources.close()

    return lifespan
