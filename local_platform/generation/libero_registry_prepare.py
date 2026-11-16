"""Preview and resume bounded installation of the reviewed LIBERO registry."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import tempfile
import time

from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.native.content import digest
from . import libero_registry_sources as sources
from local_platform.data_assets.transfers import TransferBudget, download, exclusive, ordinary_directory
from .source_replay import checked_file, file_hash, inspect_source

GIB = 1024**3


def _paths(root):
    cache = ordinary_directory(root, '.cache/downloads/source-replay/libero-registry')
    installed = ordinary_directory(root, '.local-data/source-replay')
    return cache, installed


def _status(source, root, cache, installed):
    target, archive = installed/source['id'], cache/(source['id']+'.hdf5')
    if target.exists() or target.is_symlink():
        identity = sources.source_identity(source['id'], root, fresh=True)
        return {'status':'installed', 'remaining_bytes':0, 'episodes':len(identity['episodes'])}
    if archive.exists() or archive.is_symlink():
        checked_file(archive, source, fresh=True)
        return {'status':'cached', 'remaining_bytes':0}
    partial = cache/(source['id']+'.partial')
    if partial.is_symlink():
        raise ValueError('Source partial must be an ordinary file')
    count = partial.stat().st_size if partial.exists() else 0
    if count > source['size_bytes']:
        raise ValueError('Existing source partial is oversized and is preserved')
    return {'status':'partial' if count else 'missing', 'remaining_bytes':source['size_bytes']-count}


def make_plan(source_ids, runtime_root, *, max_source_bytes=8*GIB, max_network_bytes=12*GIB,
              minimum_free_bytes=100*GIB, other_reserved_bytes=79*GIB, output_reserved_bytes=4*GIB,
              max_seconds_per_file=3600, max_total_seconds=14400):
    ids = list(source_ids)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('Select at least one unique registered source')
    limits = dict(max_source_bytes=max_source_bytes, max_network_bytes=max_network_bytes,
                  minimum_free_bytes=minimum_free_bytes, other_reserved_bytes=other_reserved_bytes,
                  output_reserved_bytes=output_reserved_bytes, max_seconds_per_file=max_seconds_per_file,
                  max_total_seconds=max_total_seconds, workers=2)
    if any(type(value) is not int or value < 0 for value in limits.values()) or not max_source_bytes or not max_network_bytes or not max_seconds_per_file or not max_total_seconds:
        raise ValueError('Source preparation budgets must be explicit nonnegative integers')
    registered = [sources.definition(source_id) for source_id in ids]
    if sum(s['size_bytes'] for s in registered) > max_source_bytes:
        raise ValueError('Selected source files exceed the stage source-byte budget')
    root = Path(runtime_root).resolve()
    cache, installed = _paths(root)
    if cache.stat().st_dev != installed.stat().st_dev:
        raise ValueError('Source cache and installation require the same filesystem for no-copy hardlinks')
    rows = [{'source_id':s['id'], 'size_bytes':s['size_bytes'], 'sha256':s['sha256'],
             **_status(s, root, cache, installed)} for s in registered]
    required = minimum_free_bytes+other_reserved_bytes+output_reserved_bytes+sum(r['remaining_bytes'] for r in rows)
    free = shutil.disk_usage(root).free
    if free < required:
        raise ValueError('Source plan would violate free-space/reservation budget')
    value = {'schema_version':'generation-libero-prepare-plan.v1', 'runtime_root':str(root),
             'created_at':datetime.now(timezone.utc).isoformat(), 'registry_sha256':file_hash(sources.REGISTRY_PATH),
             'source_ids':ids, 'sources':rows, 'limits':limits, 'free_bytes_at_preview':free,
             'required_free_bytes_at_preview':required, 'source_bytes':sum(s['size_bytes'] for s in registered),
             'purpose':'Fixed official metadata/actions, no code/models; installation does not admit a native generation recipe.'}
    value['sha256'] = digest(value)
    return value


def _install(source, root, archive, installed):
    destination = installed/source['id']
    if destination.exists() or destination.is_symlink():
        return sources.source_identity(source['id'], root, fresh=True)
    checked_file(archive, source, fresh=True)
    stage = Path(tempfile.mkdtemp(dir=installed, prefix='.preparing-libero-registry-'))
    try:
        os.link(archive, stage/'trajectory.h5')
        checked_file(stage/'trajectory.h5', source['files']['trajectory.h5'], fresh=True)
        episodes = inspect_source(source, stage)
        atomic_json(stage/'manifest.json', {'schema_version':'generation-source.v1', 'source':source, 'episodes':episodes})
        if destination.exists() or destination.is_symlink():
            raise FileExistsError('Source installation appeared concurrently; preserved')
        stage.rename(destination)
    finally:
        if stage.exists():
            shutil.rmtree(stage)  # Only this invocation's unpublished staging directory.
    return sources.source_identity(source['id'], root, fresh=True)


def apply_plan(plan, state_path, *, opener=None):
    if (plan.get('schema_version') != 'generation-libero-prepare-plan.v1' or
            plan.get('sha256') != digest({k:v for k,v in plan.items() if k != 'sha256'}) or
            plan.get('registry_sha256') != file_hash(sources.REGISTRY_PATH)):
        raise ValueError('Source preparation plan or registry changed')
    root, limits = Path(plan['runtime_root']).resolve(), plan['limits']
    registered = [sources.definition(source_id) for source_id in plan['source_ids']]
    expected = [{k:s[k] for k in ('sha256', 'size_bytes')} | {'source_id':s['id']} for s in registered]
    if ([{k:r[k] for k in ('source_id', 'sha256', 'size_bytes')} for r in plan['sources']] != expected or
            len({s['id'] for s in registered}) != len(registered) or not registered or
            sum(s['size_bytes'] for s in registered) > limits['max_source_bytes'] or limits['workers'] != 2):
        raise ValueError('Source plan selection or budget differs from registry')
    cache, installed = _paths(root)
    if cache.stat().st_dev != installed.stat().st_dev:
        raise ValueError('Source installation requires same-filesystem hardlinks')
    state_path = Path(state_path)
    if state_path.is_symlink():
        raise ValueError('Source preparation state must not be a symlink')
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(state_path.with_suffix('.lock')):
        state = read_json(state_path) if state_path.exists() else {
            'schema_version':'generation-libero-prepare-state.v1', 'plan_sha256':plan['sha256'], 'sources':{}}
        if state.get('plan_sha256') != plan['sha256']:
            raise ValueError('Source preparation state belongs to another immutable plan')
        remaining = {s['id']:_status(s, root, cache, installed)['remaining_bytes'] for s in registered}
        budget = TransferBudget(root, state_path, state, max_network_bytes=limits['max_network_bytes'],
            minimum_free_bytes=limits['minimum_free_bytes'], other_reserved_bytes=limits['other_reserved_bytes'],
            output_reserved_bytes=limits['output_reserved_bytes'], remaining_sources=remaining)
        budget.disk_check()
        deadline = time.monotonic()+limits['max_total_seconds']
        state['status'] = 'running'; budget.save()
        def prepare(source):
            name = source['id']
            try:
                budget.disk_check()
                if time.monotonic() >= deadline:
                    raise ValueError('Source preparation stage time budget exhausted')
                if _status(source, root, cache, installed)['status'] == 'installed':
                    identity = sources.source_identity(name, root, fresh=True)
                else:
                    kwargs = {'opener':opener} if opener else {}
                    archive = download(source, cache, budget,
                        max_seconds=min(limits['max_seconds_per_file'], deadline-time.monotonic()), **kwargs)
                    identity = _install(source, root, archive, installed)
                result = {'status':'installed', 'directory':identity['directory'], 'source_sha256':source['sha256'],
                          'manifest_sha256':identity['manifest_sha256'], 'episodes':len(identity['episodes']),
                          'min_source_steps':min(e['steps'] for e in identity['episodes']),
                          'max_source_steps':max(e['steps'] for e in identity['episodes']),
                          'native_admission':'requires separate current-identity complete trajectory validation'}
            except Exception as exc:
                result = {'status':'failed', 'error':str(exc), 'partial_bytes_preserved':True}
            with budget.lock:
                state['sources'][name] = result; budget.save()
            return result
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(prepare, registered))
        state['status'] = 'completed' if all(r['status']=='installed' for r in results) else 'partial'
        state['finished_at'] = datetime.now(timezone.utc).isoformat(); budget.save()
        return state
