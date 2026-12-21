"""Display reads configured images, never workstation installations."""
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import threading
import time
import uuid

from local_platform.cluster_execution.artifacts import digest
from local_platform.cluster_execution.models import AttemptFenced, ClusterExecutionError
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.execution_errors import VersionReadUnavailable

EVIDENCE_UNAVAILABLE = '暂时无法读取此配方的原生验收记录，请稍后重试'
CATALOG_SOURCE_RETIRED = '上次目录检查已失效，等待新结果或手动刷新目录'


def catalog_context(service):
    configuration = service.manager.cluster_execution.executor.configuration
    index = Path(service.manager.directory) / 'generation' / 'native-validations'
    files = getattr(service, "domain_files", None)
    if files is None:
        evidence = [(p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in sorted(index.glob('*.json'))]
    else:
        evidence = [(p.name, service.records.stamp(p)) for p in service.records.paths('native-validations')]
        evidence.extend((r['path'], r['sha256']) for r in files.lookup('generation/native-validations', tree=True))
        evidence.extend((p.name, service.records.stamp(p)) for p in service.records.paths('dataset-deletions'))
    return {'config': {'routes': dict(configuration.routes),
            'profiles': {key: value.sha256 for key, value in configuration.profiles.items()}},
            # Stats invalidate only this advisory cache; read_evidence still
            # checks actual content before reporting current admission.
            'evidence_index': evidence}


def _catalog(items, *, published=False):
    from local_platform.generation.catalog import ACTIVE_BENCHMARKS, manifest

    coverage = []
    for benchmark in ACTIVE_BENCHMARKS:
        recipes = [row for row in items if row['benchmark_id'] == benchmark]
        row = {'benchmark_id': benchmark, 'total_tasks': len(manifest(benchmark)['tasks']),
               'remaining_reason': ('配方发布时核验固定镜像与输入；可用性还取决于该版本的原生运行与官方导出。'
                                    if published else '目录仅用于展示；执行必须重新预检目标镜像和原生资格。')}
        for key, method in [('script', 'SCRIPT_PLANNER'), ('policy', 'POLICY_ROLLOUT'),
                            ('augmentation', 'DEMO_AUGMENT'), ('source_replay', 'SOURCE_REPLAY')]:
            row['implemented_' + key + '_tasks'] = len({item['task_id'] for item in recipes if item['method'] == method})
            row['validated_' + key + '_tasks'] = len({item['task_id'] for item in recipes
                if item['method'] == method and item['available']})
        coverage.append(row)
    return {'schema_version': 'generation-catalog.v1', 'items': items, 'coverage': coverage}


class ClusterCatalogReader:
    def __init__(self, service):
        self.service = service
        self.stopped = threading.Event()
        self.condition = threading.Condition()
        self.active = 0
        self._partial_handles = {}

    def __call__(self, _config):
        return self.load(None, None)

    def read_display(self, *, refresh, reuse_only=False):
        try:
            with self._reading():
                return self._load(refresh, reuse_only=reuse_only)
        except AttemptFenced as exc:
            if not reuse_only:
                raise
            raise ClusterExecutionError(CATALOG_SOURCE_RETIRED) from exc

    def cancelled(self):
        return self.stopped.is_set() or self.service.stop.is_set()

    def load(self, _context, _key):
        with self._reading():
            return self._load(None)

    @contextmanager
    def _reading(self):
        with self.condition:
            if self.cancelled():
                raise RuntimeError('Cloud catalog reader is closed')
            self.active += 1
        try:
            yield
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()

    @contextmanager
    def _group_result(self, cluster, inspection, route, invocation, display_refresh, *, reuse_only=False):
        probes = getattr(cluster, "display_probes", None) if display_refresh is not None else None
        if probes is not None and cluster.executor.configuration.immutable_input_identity(inspection) is not None:
            from .display import DISPLAY_SCAN_TIMEOUT_SECONDS

            args = ("generation_catalog", "generation.catalog", invocation)
            deadline = time.monotonic() + DISPLAY_SCAN_TIMEOUT_SECONDS
            info, result = probes.observe(*args, route=route, start=not reuse_only, refresh=display_refresh, max_age=0)
            if reuse_only and result is None:
                raise ClusterExecutionError(CATALOG_SOURCE_RETIRED)
            reused_at = datetime.fromisoformat(info["checked_at"]) if result is not None else None
            while result is None:
                if not info.get("refreshing"):
                    raise ClusterExecutionError(info.get("error") or "目录检查缺少已发布结果")
                if self.cancelled():
                    raise RuntimeError("Cloud catalog read cancelled")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Timed out waiting for the shared catalog check")
                self.stopped.wait(.25)
                info, result = probes.observe(*args, route=route)
            attempt = probes.store.get(info["attempt_id"])
            envelope = attempt["envelope"]
            if (attempt["scope"] != args[0] or envelope["handler"] != args[1]
                    or envelope["image_digest"] != inspection.image):
                raise AttemptFenced("Published catalog belongs to a different handler or image")
            handle = RemoteHandle(probes.runner, attempt)
            yield result, reused_at, handle
            handle.assert_current(require_completed=True)
        elif reuse_only:
            raise ClusterExecutionError(CATALOG_SOURCE_RETIRED)
        else:
            checked = RemoteWorkerRunner(cluster).run("generation_catalog", "catalog-" + uuid.uuid4().hex,
                "generation.catalog", invocation, route=route, cancelled=self.cancelled)
            try:
                yield checked.result, None, checked.handle
                checked.assert_current()
            finally:
                try:
                    checked.handle.cleanup_inputs()
                finally:
                    checked.close()

    def _load(self, display_refresh, *, reuse_only=False):
        from local_platform.generation.catalog import recipe_definitions
        cluster = self.service.manager.cluster_execution
        groups, routes, items = defaultdict(list), {}, []
        reused_checks = []
        partial_handles = {}
        for recipe, _ in recipe_definitions():
            route = 'generation.' + recipe['provider']
            try:
                execution = cluster.profile_for('cli.generation', route=route)
                scan_route = 'generation_catalog.' + recipe['provider']
                if scan_route not in cluster.executor.configuration.routes:
                    scan_route = route
                inspection = cluster.profile_for('generation.catalog', route=scan_route)
                if inspection.image != execution.image:
                    raise ValueError('Catalog and execution must inspect the same immutable image')
                key = (execution.id, inspection.id)
                groups[key].append(recipe)
                routes[key] = scan_route
            except ValueError as exc:
                items.append({**recipe, 'available': False, 'dependencies_ready': False,
                              'validation_status': 'unverified', 'reason': str(exc)})
        for key, declarations in groups.items():
            if self.cancelled():
                raise RuntimeError('Cloud catalog read cancelled')
            route = routes[key]
            execution = cluster.executor.configuration.profiles[key[0]]
            inspection = cluster.profile_for('generation.catalog', route=route)
            invocation = {'recipe_ids': [row['id'] for row in declarations]}
            with self._group_result(cluster, inspection, route, invocation, display_refresh,
                                    reuse_only=reuse_only) as (value, reused_at, handle):
                if reused_at is not None:
                    reused_checks.append(reused_at)
                if value.get('cluster') != {'image_digest': inspection.image, 'profile_sha256': inspection.sha256}:
                    raise AttemptFenced('Catalog image/profile differs from its configured allocation')
                returned = value['catalog']['items']
                if (len(returned) != len(declarations)
                        or {row['id'] for row in returned} != {row['id'] for row in declarations}):
                    raise ValueError('Target image catalog differs from the declared recipe set')
                for recipe in returned:
                    identity = digest({'recipe_identity': recipe['identity_sha256'],
                        'image_digest': execution.image, 'profile_sha256': execution.sha256,
                        'worker_code_sha256': value['worker_code_sha256']})
                    item = self._with_evidence(recipe, identity, display=display_refresh is not None)
                    items.append(item)
                    if item['validation_status'] == 'temporarily_unavailable':
                        partial_handles[(item['id'], identity)] = handle
        catalog = _catalog(items)
        if display_refresh is not None:
            with self.condition:
                # Keep the attempt identity only. The verified result and its cache pin are closed.
                self._partial_handles = partial_handles
        if reused_checks:
            catalog['reused_worker_checked_at'] = min(reused_checks).isoformat()
        return catalog

    def _with_evidence(self, recipe, identity, *, display):
        from local_platform.generation.native_validation import service_evidence
        from .service import with_validation_summary

        try:
            proof = service_evidence(self.service, recipe['id'], identity)
        except VersionReadUnavailable:
            if not display:
                raise
            return {**with_validation_summary(recipe, None, missing='temporarily_unavailable'),
                    'identity_sha256': identity, 'validation_evidence': None,
                    'available': False, 'reason': EVIDENCE_UNAVAILABLE}
        admitted = bool(proof) and recipe.get('dependencies_ready') is True
        return {**with_validation_summary(recipe, proof if admitted else None),
                'identity_sha256': identity, 'validation_evidence': proof, 'available': admitted,
                'reason': '' if admitted else recipe.get('dependency_reason') or
                          '目标镜像尚无当前原生生成与官方导出验收，请执行实时预检'}

    def reread_evidence(self, catalog):
        """Retry only unreadable admissions against their original observed recipe identities."""
        from local_platform.generation.acceptance import evidence_meets_minimum

        items = []
        with self._reading():
            with self.condition:
                handles = self._partial_handles
            checked = {}
            for item in catalog['items']:
                if self.cancelled():
                    raise RuntimeError('Cloud catalog read cancelled')
                if item.get('validation_status') == 'temporarily_unavailable':
                    handle = handles.get((item['id'], item['identity_sha256']))
                    if handle is None:
                        raise AttemptFenced('Missing source attempt for catalog evidence')
                    if handle.attempt_id not in checked:
                        handle.assert_current(require_completed=True)
                        checked[handle.attempt_id] = handle
                    item = self._with_evidence(item, item['identity_sha256'], display=True)
                    proof = item['validation_evidence'] or {}
                    item['validation_evidence_verified'] = bool(
                        proof.get('identity_sha256') == item['identity_sha256'] and
                        evidence_meets_minimum(proof, official_mimicgen=item.get('method') == 'DEMO_AUGMENT'))
                items.append(item)
            for handle in checked.values():
                handle.assert_current(require_completed=True)
            return _catalog(items)

    def stop(self):
        self.stopped.set()

    def close(self):
        self.stop()
        with self.condition:
            if not self.condition.wait_for(lambda: self.active == 0, timeout=40):
                raise RuntimeError('Cloud catalog tasks have not finished reclamation')
