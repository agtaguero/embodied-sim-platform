"""One bounded CPU/I/O worker for a pinned official release; no native execution."""
from __future__ import annotations
import os
from pathlib import Path
import resource
import signal
import sys
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.data_assets.transfers import TransferBudget, download, ordinary_directory, exclusive
from .source_integrity import checked_file
from .checker_identity import checker_identity

LOADED_CHECKER_IDENTITY = checker_identity()

from .acquisition_io import inspect_archive, open_public, stamp
from .registry import OfficialSourceRegistry, digest


def cache_candidates(runtime_root, source):
    # Formal sources take precedence; cache is only an optional installation aid.
    installed = Path(runtime_root)/'.local-data/source-replay'/source['id']
    base = Path(runtime_root)/'.cache/downloads'
    replay = base/'source-replay'
    candidates = [installed/('source.'+source['archive'])]
    if source['archive'] == 'hdf5':
        candidates.append(installed/'trajectory.h5')
    else:
        # Several reviewed task bindings can share one immutable ZIP/TAR.
        # Exact size/SHA checks below remain authoritative for every candidate.
        candidates.extend(sorted(installed.parent.glob('*/source.'+source['archive'])))
    candidates.append(replay/(source['id']+'.'+source['archive']))
    if source['id'] == 'maniskill-RollBall-v1-joint':
        candidates.append(replay/'maniskill-RollBall-v1.zip')
    candidates.append(replay/'libero-registry'/(source['id']+'.hdf5'))
    candidates.extend((replay/'libero-suite-expansion').glob('*.hdf5'))
    for group in ('generation-next-three-20250819-v1','generation-next-eight-202508-v1'):
        candidates.append(base/'robocasa'/group/source['task_id']/'lerobot.tar')
    if source['id'] == 'robocasa-counter-to-sink-pretrain-20250819-bootstrap-v2':
        candidates.append(base/'robocasa/generation-sink-20250819/lerobot.tar')
    return list(dict.fromkeys(candidates))


def clear_inspection(root, source, state):
    """Remove only two known scratch files with this immutable source owner."""
    folder, marker = root/'inspection', root/'inspection-owner.json'
    owner = {'source_record_sha256':digest(source), 'files':['trajectory.h5','trajectory.json']}
    if folder.is_symlink() or marker.is_symlink():
        raise ValueError('Inspection scratch cannot be a symlink')
    if any(root.glob('inspect-*')):
        raise ValueError('Unowned legacy inspection directory is preserved; cannot allocate more scratch')
    if folder.exists():
        if not marker.is_file() or read_json(marker) != owner:
            raise ValueError('Unowned inspection scratch is preserved')
        files = list(folder.iterdir())
        for path in files:
            if path.name not in owner['files']:
                raise ValueError('Unrecognized inspection scratch is preserved')
            stamp(path)
        for path in files: path.unlink()
        folder.rmdir()
        state['scratch_cleanups'] = state.get('scratch_cleanups',0)+1
    elif marker.exists() and read_json(marker) != owner:
        raise ValueError('Inspection owner differs from pinned source')
    return folder, marker, owner


def run(request, *, opener=None):
    root = Path(request['operation_root'])
    resume = request.get('resume_root')
    if resume is not None:
        import shutil
        source = Path(resume)
        if source.is_symlink() or not source.is_dir():
            raise ValueError('Remote acquisition checkpoint must be an ordinary input directory')
        root.mkdir(parents=True, exist_ok=True)
        source_name = 'source.' + request['source']['archive']
        for path in sorted(source.rglob('*')):
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ValueError('Remote acquisition checkpoint contains an unsafe entry')
            if path.is_file():
                name = path.relative_to(source).as_posix()
                if not (name in {source_name, 'source.copy.partial', 'budget.json', 'inspection-owner.json'}
                        or name.startswith(('transport/', 'inspection/'))):
                    raise ValueError('Remote acquisition checkpoint contains an unowned file')
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with path.open('rb') as incoming, target.open('xb') as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
    if any(p.is_symlink() for p in (root,*root.parents)):
        raise ValueError('Acquisition storage contains a symlink')
    with exclusive(root/'operation.lock'):
        return _run(request, opener=opener)


def _run(request, *, opener=None):
    root = Path(request['operation_root'])
    source, limits = request['source'], request['limits']
    registered = OfficialSourceRegistry(request['registry_root']).definition(source['id'])
    if digest(registered) != digest(source) or digest(source) != request['source_record_sha256']:
        raise ValueError('Pinned official source record changed')
    directory = ordinary_directory(root, 'transport')
    state_path = root/'budget.json'
    if state_path.is_symlink():
        raise ValueError('Acquisition budget cannot be a symlink')
    state = read_json(state_path) if state_path.exists() else {'source_record_sha256':digest(source)}
    if state.get('source_record_sha256') != digest(source):
        raise ValueError('Transfer state belongs to a different source identity')
    scratch, marker, owner = clear_inspection(root,source,state)
    budget = TransferBudget(root, state_path, state, max_network_bytes=limits['max_network_bytes'],
        minimum_free_bytes=limits['minimum_free_bytes'], other_reserved_bytes=0,
        output_reserved_bytes=limits['max_storage_bytes'], remaining_sources={source['id']:source['size_bytes']})
    destination = root/('source.'+source['archive'])
    obtained = 'EXISTING_BINDING'
    budget.disk_check()
    if not destination.exists():
        cached = None
        for candidate in cache_candidates(request['runtime_root'], source):
            if not candidate.exists(): continue
            try:
                if stamp(candidate)[2] != source['size_bytes']: continue
                checked_file(candidate, source, fresh=True)
                cached = candidate; break
            except (ValueError, OSError):
                # Preserve invalid/unrelated cache files; they are never repaired in place.
                continue
        obtained = ('SOURCE_REUSE' if cached.is_relative_to(Path(request['runtime_root'])/'.local-data/source-replay')
                    else 'CACHE_REUSE') if cached else 'FIXED_HTTPS'
        if cached is None:
            def controlled_open(req, timeout):
                return open_public(req,timeout,budget=budget,max_requests=limits['max_requests'])
            cached = download(source, directory, budget, chunk_bytes=4*1024**2,
                max_requests=limits['max_requests'], max_seconds=request['remaining_seconds'],
                opener=opener or controlled_open)
        staging = root/'source.copy.partial'
        if staging.exists():
            # This operation owns this unpublished copy; original and transfer partial are preserved.
            stamp(staging); staging.unlink()
        with cached.open('rb') as src, staging.open('xb') as dst:
            while block := src.read(1024**2):
                dst.write(block)
                if dst.tell() > source['size_bytes']: raise ValueError('Source copy exceeded fixed byte size')
            dst.flush(); os.fsync(dst.fileno())
        checked_file(staging, source, fresh=True)
        os.link(staging, destination); staging.unlink()
    checked_file(destination, source, fresh=True)
    result = {'availability':'AVAILABLE', 'integrity':'PASSED', 'readability':'NOT_CHECKED',
        'task_result':'NOT_CHECKED', 'obtained_by':obtained, 'source_sha256':source['sha256'],
        'source_record_sha256':digest(source), 'size_bytes':source['size_bytes'],
        'file_name':destination.name, 'fingerprint':stamp(destination), 'errors':[]}
    before_checker = checker_identity(runtime=True)
    result.update(checker_identity=before_checker, checker_identity_stable=True)
    try:
        budget.disk_check()
        atomic_json(marker,owner)
        scratch.mkdir()
        if before_checker != LOADED_CHECKER_IDENTITY:
            result.update(readability='NOT_CHECKED', archive_readability='NOT_CHECKED',
                          checker_identity_stable=False,
                          errors=['格式检查器身份在加载后变化；请启动新检查'])
        else:
            result.update(inspect_archive(destination, source, scratch, limits['max_expanded_bytes']))
    except (ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
        result.update(readability='FAILED', errors=[str(exc)[:500]])
    finally:
        clear_inspection(root,source,state)
    if checker_identity(runtime=True) != before_checker:
        result.update(readability='NOT_CHECKED', archive_readability='NOT_CHECKED',
                      checker_identity_stable=False,
                      errors=['格式检查器代码或库版本在检查期间变化；结果仅保留为历史，请重新检查'])
    if stamp(destination) != result['fingerprint']:
        raise ValueError('Source changed during format check')
    budget.save()
    result['network_received_bytes'] = state.get('network_received_bytes',0)
    result['network_reserved_bytes'] = state.get('network_reserved_bytes',0)
    # The owned final file replaces only our verified transport duplicate.
    transport = directory/(source['id']+'.hdf5')
    if transport.exists():
        checked_file(transport, source, fresh=True)
        transport.unlink()
    return result


def main():
    import ctypes
    # The startup gate already bound this worker to its dedicated supervisor.
    # Request a checkpoint on supervisor loss; its lifetime pipe separately
    # handles a controller crash without abandoning the worker's descendants.
    parent_pid = os.getppid()
    if (parent_pid <= 1 or ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) != 0
            or os.getppid() != parent_pid):
        raise RuntimeError('Acquisition supervisor exited before worker startup')
    request_file, response_file = map(Path, sys.argv[1:])
    request = read_json(request_file)
    def cancelled(*_): raise KeyboardInterrupt('Acquisition interrupted; transfer checkpoint retained')
    signal.signal(signal.SIGTERM, cancelled)
    resource.setrlimit(resource.RLIMIT_AS, (3*1024**3, 3*1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (max(1,int(request['remaining_seconds'])+1), max(2,int(request['remaining_seconds'])+2)))
    resource.setrlimit(resource.RLIMIT_NOFILE, (128,128))
    resource.setrlimit(resource.RLIMIT_FSIZE, (request['limits']['max_storage_bytes'],request['limits']['max_storage_bytes']))
    try:
        result = {'ok':True,'result':run(request)}
    except BaseException as exc:
        result = {'ok':False,'error':str(exc)[:500] or type(exc).__name__}
    atomic_json(response_file, result)


if __name__ == '__main__':
    main()
