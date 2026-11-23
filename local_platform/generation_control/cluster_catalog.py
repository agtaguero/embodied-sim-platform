"""Display reads configured images, never workstation installations."""
from collections import defaultdict
from pathlib import Path
import threading
import uuid

from local_platform.cluster_execution.artifacts import digest
from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.runner import RemoteWorkerRunner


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


class ClusterCatalogReader:
    def __init__(self, service):
        self.service = service
        self.stopped = threading.Event()
        self.condition = threading.Condition()
        self.active = 0

    def __call__(self, _config):
        return self.load(None, None)

    def cancelled(self):
        return self.stopped.is_set() or self.service.stop.is_set()

    def load(self, _context, _key):
        with self.condition:
            if self.cancelled():
                raise RuntimeError('Cloud catalog reader is closed')
            self.active += 1
        try:
            return self._load()
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()

    def _load(self):
        from local_platform.generation.catalog import recipe_definitions, ACTIVE_BENCHMARKS, manifest
        from local_platform.generation.native_validation import service_evidence
        cluster = self.service.manager.cluster_execution
        groups, routes, items = defaultdict(list), {}, []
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
            verified = RemoteWorkerRunner(cluster).run('generation_catalog', 'catalog-' + uuid.uuid4().hex,
                'generation.catalog', {'recipe_ids': [row['id'] for row in declarations]},
                route=route, cancelled=self.cancelled)
            try:
                value = verified.result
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
                    proof = service_evidence(self.service, recipe['id'], identity)
                    admitted = bool(proof) and recipe.get('dependencies_ready') is True
                    items.append({**recipe, 'identity_sha256': identity, 'validation_evidence': proof,
                        'available': admitted, 'validation_status': 'validated' if admitted else 'unverified',
                        'reason': '' if admitted else recipe.get('dependency_reason') or
                                  '目标镜像尚无当前原生生成与官方导出验收，请执行实时预检'})
                verified.assert_current()
            finally:
                try:
                    verified.handle.cleanup_inputs()
                finally:
                    verified.close()
        coverage = []
        for benchmark in ACTIVE_BENCHMARKS:
            recipes = [row for row in items if row['benchmark_id'] == benchmark]
            row = {'benchmark_id': benchmark, 'total_tasks': len(manifest(benchmark)['tasks']),
                   'remaining_reason': '目录仅用于展示；执行必须重新预检目标镜像和原生资格。'}
            for key, method in [('script', 'SCRIPT_PLANNER'), ('policy', 'POLICY_ROLLOUT'),
                                ('augmentation', 'DEMO_AUGMENT'), ('source_replay', 'SOURCE_REPLAY')]:
                row['implemented_' + key + '_tasks'] = len({item['task_id'] for item in recipes if item['method'] == method})
                row['validated_' + key + '_tasks'] = len({item['task_id'] for item in recipes
                    if item['method'] == method and item['available']})
            coverage.append(row)
        return {'schema_version': 'generation-catalog.v1', 'items': items, 'coverage': coverage}

    def stop(self):
        self.stopped.set()

    def close(self):
        self.stop()
        with self.condition:
            if not self.condition.wait_for(lambda: self.active == 0, timeout=40):
                raise RuntimeError('Cloud catalog tasks have not finished reclamation')
