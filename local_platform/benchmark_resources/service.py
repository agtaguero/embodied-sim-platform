"""Read-only Benchmark resource projection and existing execution entry points."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlencode

from fastapi import HTTPException

from local_platform.runs.media_api import read_manifest
from local_platform.runs.models import RunCreate
from .catalog import BENCHMARKS, ROOT, build_catalog
from .files import read_file, visual_bundle


class BenchmarkResources:
    def __init__(self, manager, *, project=ROOT, published=None):
        self.manager, self.project = manager, Path(project)
        self.published = published
        self.cache = {}
        self.catalog_locks = {name: threading.Lock() for name in BENCHMARKS}
        self.bundles = {}
        self.lock = threading.RLock()

    def catalog(self, benchmark, refresh=False):
        if benchmark not in BENCHMARKS:
            raise HTTPException(404, 'Benchmark 不存在')
        requested_at = time.monotonic()
        with self.catalog_locks[benchmark]:
            if self.published is not None:
                if benchmark not in self.cache or refresh:
                    self.cache[benchmark] = self.published.load(benchmark)
                return self.cache[benchmark]
            config = self.manager.config()
            manifest = self.project / 'config/runtime-specs' / benchmark / 'tasks.json'
            key = (json.dumps(config, sort_keys=True), manifest.stat().st_mtime_ns)
            cached = self.cache.get(benchmark)
            if cached and cached[0] == key:
                age = requested_at - cached[1]
                if age <= 0 or (not refresh and age <= 120):
                    return cached[2]
            catalog = build_catalog(benchmark, config, self.project)
            self.cache[benchmark] = (key, time.monotonic(), catalog)
            return catalog

    def summary(self):
        # Navigation remains cheap even when an asset installation is large.
        items = []
        for benchmark, (name, engine) in BENCHMARKS.items():
            if self.published is not None:
                if benchmark in self.published.refs:
                    catalog = self.cache.get(benchmark)
                    items.append({'id': benchmark, 'name': name, 'engine': engine,
                                  'task_count': len(catalog['tasks']) if catalog else None,
                                  'manifest_sha256': catalog['manifest_sha256'] if catalog else None,
                                  'catalog_ref': self.published.refs[benchmark]})
                continue
            raw = (self.project / 'config/runtime-specs' / benchmark / 'tasks.json').read_bytes()
            manifest = json.loads(raw)
            items.append({'id': benchmark, 'name': name, 'engine': engine, 'task_count': len(manifest['tasks']),
                          'manifest_sha256': hashlib.sha256(raw).hexdigest()})
        return {'items': items, 'read_only': True}

    @staticmethod
    def compact(item):
        return {k: v for k, v in item.items()
                if k not in {'definition', 'scene_definition', 'dependencies', 'dependency_tokens', 'evidence', 'warnings'}}

    def checks_supported(self, benchmark):
        if benchmark == 'robodojo':
            return False
        cluster = getattr(self.manager, 'cluster_execution', None)
        if cluster is not None:
            try:
                from local_platform.cluster_execution.environment_routes import environment_profile
                environment_profile(cluster, benchmark)
            except ValueError:
                return False
        return True

    def listing(self, benchmark, kind, query='', page=1, page_size=24, collection='', refresh=False, *, native_id=''):
        catalog = self.catalog(benchmark, refresh)
        rows = catalog['tasks' if kind == 'task' else 'assets']
        needle = query.strip().casefold()
        rows = [row for row in rows if (not native_id or row.get('native_id') == native_id)
                and (not collection or row.get('collection_id') == collection)
                and (not needle or needle in ' '.join(str(row.get(k, '')) for k in ('name', 'path', 'native_id', 'suite')).casefold())]
        total = len(rows)
        return {'items': [self.compact(row) for row in rows[(page - 1) * page_size:page * page_size]],
                'total': total, 'page': page, 'page_size': page_size, 'total_pages': max(1, (total + page_size - 1) // page_size),
                'collections': catalog['collections'], 'source': catalog['source'],
                'manifest_sha256': catalog['manifest_sha256'], 'asset_count': len(catalog['assets']),
                'task_count': len(catalog['tasks']), 'built_at': catalog['built_at'],
                'suite_check_supported': self.checks_supported(benchmark),
                **({'catalog_ref': catalog['catalog_ref']} if 'catalog_ref' in catalog else {})}

    def get(self, benchmark, kind, identifier):
        catalog = self.catalog(benchmark)
        item = next((row for row in catalog['tasks' if kind == 'task' else 'assets'] if row['id'] == identifier), None)
        if item is None:
            raise HTTPException(404, '此官方资源不在当前目录中，请刷新目录')
        return catalog, item

    def detail(self, benchmark, kind, identifier):
        catalog, item = self.get(benchmark, kind, identifier)
        result = dict(item, source=catalog['source'], engine=catalog['engine'])
        if kind == 'task':
            dependencies = set(item['dependencies'])
            result['related'] = [self.compact(a) for a in catalog['assets'] if a['id'] in dependencies]
            result['dependency_note'] = '以下为固定声明引用或候选资产池。场景中的实际物体、布局和初态由原生任务 reset 决定。'
            result['collections'] = catalog['collections']
            result['links'] = [{'label': '打开原生评测', 'href': '#/evaluation/' + benchmark}]
            result['preview_supported'] = self.checks_supported(benchmark)
            if benchmark == 'robodojo':
                result['preview_note'] = 'RoboDojo 通过原生评测入口查看任务场景录像；资产模型可直接预览。'
            elif not result['preview_supported']:
                result['preview_note'] = '本站尚未配置通用任务场景预览执行器。可查看已有记录，或打开该基准的原生评测。'
            else:
                result['preview_note'] = '通过现有环境检查队列运行 1 步并读取实际相机图像；不产生模型评分。'
            if result['preview_supported']:
                result['links'].append({'rel': 'diagnose', 'label': '诊断试跑', 'href': '#/resources/benchmarks?' + urlencode(
                    {'benchmark': benchmark, 'kind': 'task', 'id': identifier, 'action': 'diagnose'})})
        else:
            result['related'] = [self.compact(t) for t in catalog['tasks'] if identifier in t['dependencies']]
            result['dependency_note'] = '直接关联来自任务固定声明；同包资产不表示每次运行都会使用。'
            result['collection'] = next(r for r in catalog['collections'] if r['id'] == item['collection_id'])
        return result

    def model(self, benchmark, identifier):
        catalog, item = self.get(benchmark, 'asset', identifier)
        if 'scene_definition' in item:
            raise HTTPException(422, '此资源为厨房场景配置，可在详情中查看 YAML 原文')
        if reason := item.get('preview_unavailable'):
            raise HTTPException(422, '此模型暂不能静态预览：' + reason)
        return catalog, item

    def bundle(self, benchmark, identifier):
        catalog, item = self.model(benchmark, identifier)
        url = f'/api/benchmark-resources/{benchmark}/assets/{identifier}/file'
        if self.published is not None:
            return self.published.bundle(catalog, self.published.package(catalog, identifier)['bundle'], url)
        root = next(r for r in catalog['roots'] if r.key == item['root'])
        bundle = visual_bundle(root.path, item, url)
        with self.lock:
            if len(self.bundles) >= 32:
                self.bundles.pop(next(iter(self.bundles)))
            self.bundles[benchmark, identifier] = (root.path, bundle)
        return bundle

    def _published_file(self, benchmark, identifier, path, sha256):
        catalog, _ = self.model(benchmark, identifier)
        package = self.published.package(catalog, identifier)['bundle']
        row = next((row for row in self.published.bundle(catalog, package, '')['files'] if row['path'] == path), None)
        if row is None:
            raise HTTPException(404, '文件不属于该资产的视觉依赖')
        if row['sha256'] != sha256:
            raise HTTPException(409, '资产文件已变化，请重新加载预览')
        return catalog, row

    def transfer_part(self, benchmark, identifier, path, sha256, index):
        if self.published is None:
            raise HTTPException(404, '此目录未发布分段模型文件')
        catalog, row = self._published_file(benchmark, identifier, path, sha256)
        return self.published.part(catalog, row, index)

    def content(self, benchmark, identifier, path, sha256):
        if self.published is not None:
            catalog, row = self._published_file(benchmark, identifier, path, sha256)
            return self.published.blob(catalog, row, read=True)
        with self.lock:
            cached = self.bundles.get((benchmark, identifier))
        if cached is None:
            self.bundle(benchmark, identifier)
            with self.lock:
                cached = self.bundles[benchmark, identifier]
        root_path, bundle = cached
        declared = next((row for row in bundle['files'] if row['path'] == path), None)
        if declared is None:
            raise HTTPException(404, '文件不属于该资产的视觉依赖')
        if declared['sha256'] != sha256:
            raise HTTPException(409, '资产文件已变化，请重新加载预览')
        catalog, item = self.get(benchmark, 'asset', identifier)
        root = next(r for r in catalog['roots'] if r.key == item['root'])
        if root.path != root_path:
            raise HTTPException(409, '资产安装位置已变化，请重新加载预览')
        raw = read_file(root.path, path)
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise HTTPException(409, '资产文件在预览期间发生变化')
        return raw

    def previews(self, benchmark, identifier):
        _, task = self.get(benchmark, 'task', identifier)
        rows = self.manager.store.benchmark_previews(benchmark, task['native_id'], 'benchmark-preview:' + identifier)
        results = []
        for run in rows:
            try:
                media = read_manifest(self.manager.directory / 'runs' / run['id'], run)
            except (OSError, ValueError):
                media = {}
            results.append({'id': run['id'], 'status': run['status'], 'created_at': run['created_at'],
                            'seed': run.get('seed'), 'error': run.get('error'),
                            'image_url': f"/api/runs/{run['id']}/artifacts/preview.jpg" if media.get('latest_frame') else None,
                            'frame_count': media.get('frame_count', 0),
                            'href': '#/runs/history?' + urlencode({'run': run['id']})})
        return {'items': results}

    def cancel_preview(self, benchmark, identifier, run_id):
        _, task = self.get(benchmark, 'task', identifier)
        run = self.manager.store.get(run_id)
        if (run.get('submission_origin') != 'benchmark-preview:' + identifier
                or run.get('benchmark_id') != benchmark or run.get('task_id') != task['native_id']):
            raise HTTPException(404, '此任务下没有该预览运行')
        return self.manager.cancel(run_id)

    def start_preview(self, benchmark, identifier, seed, key):
        _, task = self.get(benchmark, 'task', identifier)
        if benchmark == 'robodojo':
            raise HTTPException(422, 'RoboDojo 场景请通过原生评测入口运行')
        spec = RunCreate(benchmark_id=benchmark, task_id=task['native_id'],
                         backend_id='mujoco' if benchmark in {'libero', 'robocasa'} else 'sapien',
                         policy_id='zero', episodes=1, max_steps=1, seed=seed, capture_mode='preview',
                         max_wall_seconds=120, dataset_split='pretrain' if benchmark == 'robocasa' else 'target')
        # Admission, resource needs, cancellation, cluster dispatch and media
        # publication all remain owned by the established run lifecycle.
        return self.manager.submit(spec, key, submission_origin='benchmark-preview:' + identifier)
