"""Application-owned remote executor and durable reconciliation lifecycle."""
from __future__ import annotations

import logging
from functools import cached_property
import os
from pathlib import Path
import threading
import time

from fastapi import HTTPException
from local_platform.read_cache import ReadCache

MAX_CLAIMS_PER_PASS = 16


class ClusterService:
    close_after_manager = True
    @cached_property
    def display_probes(self):
        from .display_probes import DisplayProbes
        return DisplayProbes(self) if (
            getattr(self.executor, "reads_published_only", False) is True
            and self.executor.configuration.artifact_backend == "s3"
        ) else None

    def __init__(self, executor, *, interval=1.0):
        self._native_model_catalogs = ReadCache(max_entries=8)
        from .environment_routes import environment_routes

        self.executor = executor
        self.environment_routes = environment_routes(getattr(executor, "configuration", None))
        # Model families own their cluster adapters; the application attaches them.
        self.model_qualifications = self.external_models = self.native_routing = None
        self.interval = interval
        self.stop = threading.Event()
        self.thread = None
        self.detaching = False
        self.durable_dispatch = False
        self.diagnostic_thread = None
        self.last_counter_reconcile = None
        self.queue_failed = False
        self.inspection_services = ()
        self.retry_deadlines = {}
        self.rate_limited = 0

    @classmethod
    def from_environment(cls, directory, *, lookup_recipe=None):
        path = os.environ.get('SIM_PLATFORM_CLUSTER_CONFIG')
        backend = os.environ.get('SIM_PLATFORM_EXECUTION_BACKEND', 'kubernetes' if path else 'local')
        if backend not in {'local', 'kubernetes'}:
            raise ValueError('SIM_PLATFORM_EXECUTION_BACKEND must be local or kubernetes')
        if backend == 'local' and path:
            raise ValueError('A cluster configuration conflicts with the explicit local execution backend')
        if backend == 'kubernetes' and not path:
            raise ValueError('Kubernetes execution requires SIM_PLATFORM_CLUSTER_CONFIG; local fallback is forbidden')
        if backend == 'local':
            return None
        from .configuration import ClusterConfiguration
        from .executor import ClusterExecutor
        configuration = ClusterConfiguration.load(Path(path))
        return cls(ClusterExecutor.from_configuration(directory, configuration, lookup_recipe=lookup_recipe))

    def attach_model_adapters(self, *, model_qualifications, external_models, native_routing):
        if self.model_qualifications is not None or self.external_models is not None or self.native_routing is not None:
            raise RuntimeError('Cluster model adapters are already attached')
        self.model_qualifications, self.external_models = model_qualifications, external_models
        self.native_routing = native_routing
        if getattr(getattr(self.executor, "configuration", None), "release_model_qualifications", {}):
            self.executor.release_qualification_binding = model_qualifications.binding

    def start(self):
        if self.model_qualifications is None or self.external_models is None or self.native_routing is None:
            raise RuntimeError('Cluster model adapters must be attached before reconciliation starts')
        if self.thread is not None:
            raise RuntimeError('Cluster reconciliation already started')
        claim = getattr(self.executor.store, "claim_scheduler", None)
        if claim is not None:
            claim()
            self.durable_dispatch = True
        self.thread = threading.Thread(target=self._reconcile, name='cluster-reconciliation', daemon=True)
        self.thread.start()
        self.start_diagnostic_retention()

    def start_diagnostic_retention(self):
        if getattr(self.executor, "artifacts", None) is not None and self.durable_dispatch:
            self.diagnostic_thread = threading.Thread(target=self._retire_diagnostics,
                name="cluster-failure-retention", daemon=True)
            self.diagnostic_thread.start()

    def _retire_diagnostics(self):
        from .artifact_store.garbage import expire_failure_diagnostics
        while not self.stop.is_set() and not self.detaching:
            try:
                expire_failure_diagnostics(self.executor.artifacts, stopping=self.stop.is_set)
            except Exception:
                logging.getLogger(__name__).exception("Failed diagnostic retirement will resume on the next pass")
            self.stop.wait(60)

    def _reconcile(self):
        while not self.stop.is_set():
            try:
                self.reconcile_once()
            except Exception:
                logging.getLogger(__name__).exception('Remote reconciliation could not read the durable queue')
            self.stop.wait(self.interval)

    def reconcile_once(self, *, claim_new=True, attempt_ids=None):
        store = self.executor.store
        observed = True
        queue_failed = False
        retrying = getattr(self,"rate_limit_reconciliation",False) is True
        now = time.monotonic()
        if attempt_ids is not None:
            attempt_ids = set(attempt_ids)
            if retrying:
                attempt_ids.update(key for key,(due,_) in self.retry_deadlines.items() if due<=now)
        prepare = getattr(store, "prepare_queued", None)
        if prepare is not None:
            if callable(getattr(type(store), "unit_of_work", None)):
                from local_platform.persistence.business_queue import BusinessQueue
                repair = self.last_counter_reconcile is None or time.monotonic() - self.last_counter_reconcile >= 60
                try:
                    BusinessQueue(store).maintain(reconcile_counts=repair)
                    if repair:
                        self.last_counter_reconcile = time.monotonic()
                        for inspection in self.inspection_services:
                            try:
                                inspection.recover_idle()
                            except Exception:
                                observed = False
                                logging.getLogger(__name__).exception('Inspection staging recovery remains pending')
                except Exception:
                    observed = False
                    queue_failed = True
                    logging.getLogger(__name__).exception('Business queue maintenance failed')
            try:
                store.enforce_deadlines()
            except Exception:
                observed = False
                queue_failed = True
                logging.getLogger(__name__).exception('Could not enforce queued or running task deadlines')
            if claim_new:
                try:
                    # Each claim checks the live pool quota and fairness ledger.
                    # Bound the work per pass so existing attempts get reconciled.
                    for _ in range(MAX_CLAIMS_PER_PASS):
                        admitted = prepare(self.executor.configuration.namespace)
                        if admitted is None:
                            break
                        if attempt_ids is not None:
                            attempt_ids.add(admitted["attempt_id"])
                except Exception:
                    observed = False
                    queue_failed = True
                    logging.getLogger(__name__).exception('Queued task could not be bound to an attempt')
        # An individual attempt can still be retrying on an otherwise usable queue.
        if claim_new:
            self.queue_failed = queue_failed
        if attempt_ids is None:
            attempts = store.list(unreclaimed_only=True)
        else:
            attempts = []
            for identifier in sorted(attempt_ids):
                try:
                    attempt = store.get(identifier)
                except KeyError:
                    self.retry_deadlines.pop(identifier,None)
                    continue
                if not attempt["cleanup_complete"] or not attempt["objects_cleaned"]:
                    attempts.append(attempt)
                else:
                    self.retry_deadlines.pop(identifier,None)
        for attempt in attempts:
            if self.stop.is_set():
                return False
            key = attempt["attempt_id"]
            due, delay = self.retry_deadlines.get(key,(0,0))
            if retrying and due > now:
                observed = False
                continue
            try:
                if prepare is not None and attempt["state"] in {"prepared", "submitting"}:
                    self.executor.dispatch_attempt(attempt["attempt_id"])
                else:
                    self.executor.reconcile(attempt['attempt_id'])
                self.retry_deadlines.pop(key,None)
            except Exception as exc:
                observed = False
                if retrying:
                    from .kubernetes import KubernetesError, KubernetesTransportUnavailable
                    if isinstance(exc, KubernetesError) and exc.status_code == 429:
                        self.rate_limited += 1
                    if (isinstance(exc,KubernetesTransportUnavailable) or isinstance(exc,KubernetesError)
                            and (exc.status_code==429 or 500<=exc.status_code<600)):
                        delay = min(30,max(1,delay*2))
                        self.retry_deadlines[key] = (time.monotonic()+delay,delay)
                # An API outage never proves that a remote process has exited.
                logging.getLogger(__name__).exception('Remote attempt reconciliation failed: %s', attempt['attempt_id'])
                if attempt.get("last_error") != str(exc):
                    try:
                        store.note(key, error=str(exc))
                    except Exception:
                        logging.getLogger(__name__).exception("Could not record reconciliation error for %s", key)
        return observed

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=30)
            if self.thread.is_alive():
                raise RuntimeError('Cluster reconciliation is still active')
        if self.diagnostic_thread is not None:
            # The collector checks stop between objects. Finish its current bounded
            # request before closing the SQL and object clients it borrows.
            self.diagnostic_thread.join()
        # Running Pods retain their attempt records. Restart resumes reconciliation;
        # controller shutdown does not convert remote work into a local interruption.
        self.executor.close()

    def profile_for(self, handler, *, route=None):
        return self.executor.resolve_profile(route or handler, handler)

    def profile_for_model(self, model_id, models, handler, fallback_route):
        """Select an administrator profile from a trusted registered model."""
        if model_id is None:
            return self.profile_for(handler, route=fallback_route)
        from .models import AttemptFenced
        if not isinstance(model_id, str) or not model_id:
            raise ValueError('Model execution requires a registered model identity')
        if model_id.startswith('mv_'):
            registry = self.external_models.registry
            if registry is None:
                raise AttemptFenced('Managed model registry is not attached')
            model = registry.model(model_id, consumer_runtime_identity=self.external_models.consumer_identity())
            if model.get('status') != 'READY' or not isinstance(model.get('deployment'), dict):
                raise AttemptFenced('Managed model has no current deployment admission')
            profile = self.profile_for('service.external_validation',
                route=self.external_models.route_for(model['deployment']['id']))
            self.external_models.projection(model_id, profile)
        else:
            model = models._get('models', model_id)
            if model_id in getattr(self.executor.configuration, "release_model_qualifications", {}):
                model = self.model_qualifications.project_registered(model)
            from .model_profile import registered_profile
            profile = registered_profile(self.executor.configuration, model)
            if profile is None:
                raise AttemptFenced('Model requires a current target-image profile qualification')
            proof = self.model_qualifications.binding(model_id, profile)
            if model.get('cluster_qualification_sha256') != proof['qualification_sha256']:
                raise AttemptFenced('Model record differs from its registered qualification')
        if handler not in profile.handlers:
            raise AttemptFenced('Qualified model profile does not authorize this execution handler')
        return profile

    def native_profile(self, service, request):
        from .native_adapter import execution_profile
        return execution_profile(self, service, request)

    def native_warmup_capability(self, service, model_id):
        from .native_adapter import QUALIFIED_SOURCES
        settings = getattr(self.executor.configuration, "evaluation_warmup_seconds", {})
        if settings and service.source in QUALIFIED_SOURCES:
            options = (service.option_models() if service.source == "libero_native"
                       else self.native_routing.serial_model_options(service))
            if any(m["id"] == model_id and m["status"] == "READY" for m in options):
                profile = self.native_profile(service, {"model_id": model_id})
                if profile.id in settings:
                    return {"supported": True, "idle_seconds": settings[profile.id]}
        return {"supported": False}

    def native_warmup_status(self, run_id, seconds, **options):
        from .ledger.evaluation_warmup import member_status
        return member_status(self.executor.store, run_id, seconds, **options)

    def native_warmup_timing(self, run_id):
        from .ledger.evaluation_warmup import recorded_timing
        return recorded_timing(self.executor.store, run_id)

    def native_warmup_lock(self, stream_id):
        from .recipe_freeze import target_lock
        return target_lock(self.executor.store, "native-warmup:" + stream_id)

    def native_models(self, service):
        from .models import ClusterExecutionError
        from .native_adapter import catalog_profile, read_native_models
        try:
            if service.source == "simpler_native":
                routes = self.executor.configuration.routes
                if service.source not in routes and any(route.startswith(service.source + ".") for route in routes):
                    return service.paired_models(self)
            selection = None
            if service.source == "maniskill_native":
                profile, selection = self.native_routing.maniskill.catalog(self, service)
            else:
                execution = self.native_profile(service, {})
                topology = (getattr(execution, "policy", None) or {}).get("topology")
                if service.source == "simpler_native" and isinstance(topology, dict) and topology["adapter"] == "octo-simpler":
                    return service.paired_models(self)
                profile = catalog_profile(self, service, execution)
        except (ClusterExecutionError, ValueError) as exc:
            raise HTTPException(503, f"目标镜像的策略目录不可用：{exc}") from exc

        def load():
            # Failures are cached for the same window, so waiting pages and
            # reloads start at most one catalog Job per image and minute.
            try:
                return read_native_models(self, service, profile), None
            except (ClusterExecutionError, OSError, ValueError) as exc:
                return None, str(exc)
        key = (service.source, profile.id, profile.image, profile.sha256, int(time.monotonic() // 60))
        items, error = self._native_model_catalogs.get(key, load)
        if error is not None:
            raise HTTPException(503, f"目标镜像的策略目录不可用：{error}")
        if selection is not None:
            try:
                return self.native_routing.maniskill.visible_models(items, selection)
            except ValueError as exc:
                raise HTTPException(503, f"目标镜像的策略目录不可用：{exc}") from exc
        return items

    @cached_property
    def native_checks(self):
        from .native_checks import NativeChecks
        return NativeChecks(self) if (getattr(self.executor, "reads_published_only", False) is True
                                      and self.executor.configuration.artifact_backend == "s3") else None

    def prepare_native(self, service, record, contract, request, **options):
        from .native_adapter import prepare_native
        return prepare_native(self, service, record, contract, request, **options)

    def execute_native(self, service, run, value, stream, output, cancelled):
        from .native_adapter import execute_native
        return execute_native(self, service, run, value, stream, output, cancelled)

    def submit(self, scope, run_id, handler, payload):
        profile = self.profile_for(handler, route=scope)
        return self.executor.submit(scope, run_id, handler=handler, payload=payload, profile_id=profile.id)

    def snapshot(self):
        topology = 'split_api_orchestrator' if getattr(self.executor, 'reads_published_only', False) is True else None
        modes = {p.gpu_class.sharing for p in self.executor.configuration.profiles.values() if p.gpu_class}
        gpu_policy = 'exclusive_whole_device'
        if 'paired-time-slicing' in modes:
            gpu_policy = 'mixed_dedicated_pools' if 'exclusive' in modes else 'paired_time_slicing'
        return {**self.executor.snapshot(), 'attempts': self.executor.store.list(),
                'controller_topology': topology or ('single_controller_postgresql_attempts'
                                        if hasattr(self.executor.store, 'unit_of_work')
                                        else 'single_controller_local_sqlite'),
                'gpu_policy': gpu_policy}
