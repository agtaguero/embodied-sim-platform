"""Controller adapters for immutable inputs and verified attempt-private artifacts."""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, field
import errno
import json
import logging
from pathlib import Path
import shutil
import uuid

from local_platform.read_cache import file_stamp
from local_platform.execution_errors import ReplicaCacheStateError, VersionReadUnavailable
from .artifacts import (OBJECT_SCHEMA, BUNDLE_SCHEMA, INPUT_SCHEMA, MANIFEST_FILE, MAX_FILES, MAX_MANIFEST_BYTES, OUTPUT_SCHEMA,
                        bundle_inputs, canonical, digest, file_identity, ordinary, relative)
from .models import AttemptFenced, ClusterExecutionError, document_digest


class CompletedResultUnavailable(VersionReadUnavailable):
    """Reading the sealed result failed after this exact attempt's verified stop."""

    def __init__(self, attempt_id, cause):
        super().__init__(str(cause))
        self.attempt_id = attempt_id


class CompletedReplicaCacheError(ReplicaCacheStateError):
    """The completed attempt could not be read safely from this replica's cache."""

    def __init__(self, attempt_id, cause):
        super().__init__(str(cause))
        self.attempt_id = attempt_id


def stage_tree(directory, prefix='inputs'):
    """Describe files for copying; reject links instead of relocating their targets."""
    root = Path(directory).absolute()
    ordinary(root, '.')
    if not root.is_dir():
        raise ValueError('Input tree must be an ordinary directory')
    relative(prefix)
    result = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError('Portable inputs cannot contain symbolic links or special files')
        if path.is_file():
            result[prefix + '/' + path.relative_to(root).as_posix()] = path
            if len(result) > MAX_FILES:
                raise ValueError('Portable input tree exceeds its file budget')
    return result


def _reject_nonfinite(value):
    raise ValueError("Nonfinite JSON")


def _json(path, limit):
    if path.stat().st_size > limit:
        raise ValueError('Remote result exceeds its bounded JSON size')
    return json.loads(path.read_bytes(), parse_constant=_reject_nonfinite)


def _descriptor_json(directory, objects, value, name, *, maximum):
    if not isinstance(value, dict) or value.get('path') != name:
        raise ValueError('Remote result has an invalid fixed artifact descriptor')
    if type(value.get('size_bytes')) is not int or not 0 <= value['size_bytes'] <= maximum:
        raise ValueError('Remote artifact descriptor exceeds its byte budget')
    if objects:
        row = objects.row(name)
        actual = {key: row[key] for key in ('size_bytes', 'sha256')}
    else:
        path = ordinary(directory, name)
        actual = file_identity(path)
    if actual != {'sha256': value.get('sha256'), 'size_bytes': value['size_bytes']}:
        raise ValueError('Remote artifact does not match its published content identity')
    if objects:
        return json.loads(objects.read(name, maximum), parse_constant=_reject_nonfinite)
    return _json(path, maximum)


class _PinnedDownload:
    def __init__(self, result, stream):
        self.result = result
        self.stream = stream

    def __iter__(self):
        return self

    def __next__(self):
        try:
            return next(self.stream)
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.result is not None:
            owner, self.result = self.result, None
            try:
                self.stream.close()
            finally:
                owner.close()


@dataclass
class VerifiedRemoteResult:
    handle: 'RemoteHandle'
    attempt: dict
    result: dict
    directory: Path | None
    manifest: dict
    allow_failure: bool = False
    _cache_pin: object = field(default=None, repr=False, compare=False)
    _objects: object = field(default=None, repr=False, compare=False)

    def close(self):
        if self._cache_pin is not None:
            self._cache_pin.close()
        if self._objects is not None:
            self._objects.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def assert_current(self):
        self.handle.assert_current(require_completed=True, allow_terminal_failure=self.allow_failure)
        return self

    def file_row(self, name):
        relative(name)
        row = next((row for row in self.manifest['files'] if row['path'] == name), None)
        if row is None:
            raise ValueError('Requested file is not in the sealed attempt manifest')
        return row

    def path(self, name, *, maximum=None):
        row = self.file_row(name)
        if maximum is not None and row["size_bytes"] > maximum:
            raise ValueError("Sealed artifact exceeds its reader's byte budget")
        path = self._objects.path(name) if self._objects else ordinary(self.directory, name)
        if file_identity(path) != {key: row[key] for key in ('sha256', 'size_bytes')}:
            raise ValueError('Attempt artifact changed after verification')
        return path

    def json(self, name, max_bytes=16 * 1024**2):
        self.assert_current()
        if self._objects:
            self.file_row(name)
            return json.loads(self._objects.read(name, max_bytes), parse_constant=_reject_nonfinite)
        return _json(self.path(name), max_bytes)

    def _copy_verified(self, name, target):
        if self._objects:
            with target.open("xb") as output:
                self._objects.read_into(name, output)
        else:
            source = self.path(name)
            shutil.copyfile(source, target, follow_symlinks=False)
            self.path(name)

    def chunks(self, name):
        """Hold the revision until an authorized download completes or disconnects."""
        # An unstarted generator cannot run its finally when the client disconnects.
        return _PinnedDownload(self, self._file_chunks(name))

    def _file_chunks(self, name):
        from contextlib import closing
        self.assert_current()
        if self._objects:
            row = self._objects.row(name)
            self.file_row(name)
            with closing(self._objects.objects.chunks(row["object_key"], row["version_id"],
                                                      row["size_bytes"], row["sha256"])) as stream:
                yield from stream
        else:
            with self.path(name).open("rb") as stream:
                yield from iter(lambda: stream.read(1024**2), b"")

    def _domain_files(self):
        if (self.attempt.get("envelope", {}).get("payload", {}).get("schema") == OBJECT_SCHEMA
                and self.attempt.get("state") == "succeeded"):
            return self.handle.executor.artifacts.domain_files
        return None

    def copy_file(self, name, destination, *, overwrite=False):
        row = self.file_row(name)
        expected = {key: row[key] for key in ("size_bytes", "sha256")}
        destination = Path(destination)
        files = self._domain_files()
        previous = None
        if files and overwrite and (key := files.name(destination)):
            existing = files.lookup(key)
            previous = existing[0] if existing else None

        def bind():
            if files:
                files.bind(destination, self.attempt["result"]["artifact_ref"], name, expected["sha256"], previous=previous)

        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.parent / ('.remote-' + uuid.uuid4().hex)
        try:
            self._copy_verified(name, temporary)
            if file_identity(temporary) != expected:
                raise ValueError('Remote artifact changed during promotion')
            with self.handle.ownership_guard():
                self.assert_current()
                if not destination.exists() and not destination.is_symlink():
                    bind()
                    temporary.rename(destination)
                    return destination
            if destination.is_symlink():
                raise ValueError('Published destination cannot be a symbolic link')
            before = file_stamp(destination)
            identical = file_identity(destination) == expected
            with self.handle.ownership_guard():
                self.assert_current()
                if destination.is_symlink() or before != file_stamp(destination):
                    raise ValueError('Published destination changed during verification')
                if not identical:
                    if not overwrite:
                        raise ValueError('Published destination contains different content')
                    temporary.replace(destination)
                bind()
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    def copy_tree(self, prefix, destination):
        relative(prefix, root=True)
        destination = Path(destination)
        if destination.exists() or destination.is_symlink():
            raise ValueError('Remote directory publication requires a new destination')
        selected = [row for row in self.manifest['files'] if prefix == '.' or row['path'].startswith(prefix + '/')]
        if not selected:
            raise ValueError('No sealed artifacts exist under the requested output prefix')
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.parent / ('.remote-' + uuid.uuid4().hex)
        temporary.mkdir(mode=0o700)
        try:
            for row in selected:
                name = row['path'] if prefix == '.' else row['path'][len(prefix) + 1:]
                target = ordinary(temporary, name, exists=False)
                target.parent.mkdir(parents=True, exist_ok=True)
                self._copy_verified(row['path'], target)
                if file_identity(target) != {key: row[key] for key in ('sha256', 'size_bytes')}:
                    raise ValueError('Remote artifact copy does not match its sealed identity')
            with self.handle.ownership_guard():
                self.assert_current()
                files = self._domain_files()
                if files and files.name(destination):
                    for row in selected:
                        name = row['path'] if prefix == '.' else row['path'][len(prefix) + 1:]
                        files.bind(destination / name, self.attempt["result"]["artifact_ref"], row["path"], row["sha256"])
                temporary.rename(destination)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        return destination

    def verify_tree(self, prefix, destination):
        """An idempotent publication must match every sealed byte, not only JSON."""
        relative(prefix, root=True)
        destination = ordinary(Path(destination), '.')
        selected = {row['path'] if prefix == '.' else row['path'][len(prefix) + 1:]: row
                    for row in self.manifest['files'] if prefix == '.' or row['path'].startswith(prefix + '/')}
        if not selected:
            raise ValueError('No sealed artifacts exist under the requested output prefix')
        actual = set()
        for path in destination.rglob('*'):
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                raise ValueError('Existing publication contains a nonordinary entry')
            if path.is_file():
                actual.add(path.relative_to(destination).as_posix())
        if actual != set(selected):
            raise ValueError('Existing publication file inventory differs from sealed output')
        for name, row in selected.items():
            if file_identity(ordinary(destination, name)) != {key: row[key] for key in ('sha256', 'size_bytes')}:
                raise ValueError('Existing publication bytes differ from sealed output')
        self.assert_current()
        return destination

    def bind_published_tree(self, prefix, destination, files):
        """Register the final business path after the verified staging directory is promoted."""
        self.verify_tree(prefix, destination)
        with self.handle.ownership_guard():
            self.assert_current()
            for row in self.manifest["files"]:
                if row["path"].startswith(prefix + "/"):
                    name = row["path"][len(prefix) + 1:]
                    files.bind(destination / name, self.attempt["result"]["artifact_ref"], row["path"], row["sha256"])

    def readback(self, destination):
        return self.copy_tree('.', destination)


class RemoteHandle:
    def __init__(self, runner, attempt, input_directory=None):
        self.runner, self.executor = runner, runner.executor
        self.attempt_id = attempt['attempt_id']
        self.fencing_token = attempt['fencing_token']
        payload = attempt.get("envelope",{}).get("payload",{})
        local_root = getattr(runner.configuration,"controller_input_root",None)
        if input_directory is None and payload.get("schema") != OBJECT_SCHEMA and local_root and payload.get("input_subdirectory"):
            input_directory = ordinary(Path(local_root),payload["input_subdirectory"],exists=False)
        self.input_directory = input_directory

    @property
    def attempt(self):
        return self.executor.store.get(self.attempt_id)

    def ownership_guard(self):
        store = self.executor.store
        guard = getattr(store, "guard_attempt", None)
        return guard(self.attempt_id) if guard is not None else store.lock

    def assert_current(self, *, require_completed=False, allow_terminal_failure=False):
        with self.ownership_guard():
            attempt = self.attempt
            latest = self.executor.store.latest_for_run(attempt['scope'], attempt['run_id'])
            terminal_allowed = allow_terminal_failure and attempt['cleanup_complete']
            if (attempt['fencing_token'] != self.fencing_token or latest is None or latest['fencing_token'] != self.fencing_token
                    or not terminal_allowed and (attempt.get('cancelled_at') or attempt['state'] in {'cancelled', 'cancelling', 'failed'})):
                raise AttemptFenced('Remote result belongs to a cancelled or superseded attempt')
            if require_completed and (not attempt['cleanup_complete'] or not terminal_allowed and attempt['state'] != 'succeeded'):
                raise AttemptFenced('Remote work has not completed verified reclamation')
        return self

    def cancel(self):
        return self.executor.cancel(self.attempt_id)

    def wait(self, timeout=None, cancelled=None, *, allow_failure=False):
        from local_platform.persistence.business_queue import ControllerDetached, current_work
        poll_cancel = cancelled
        if current_work() is not None:
            def poll_cancel():
                if getattr(self.runner.service, "detaching", False) is True:
                    raise ControllerDetached()
                return cancelled() if cancelled is not None else False
        attempt = self.executor.wait(self.attempt_id, timeout=timeout, cancelled=poll_cancel)
        if not attempt['cleanup_complete']:
            raise ClusterExecutionError('Remote cleanup has not been verified')
        if attempt['state'] != 'succeeded' and not allow_failure:
            raise ClusterExecutionError('Remote attempt ' + attempt['state'] + ': ' + str(attempt.get('last_error') or 'worker failed'))
        self.assert_current(require_completed=True, allow_terminal_failure=allow_failure)
        try:
            return self.runner.verify(self, attempt, allow_failure=allow_failure)
        except ReplicaCacheStateError as exc:
            raise CompletedReplicaCacheError(self.attempt_id, exc) from exc
        except VersionReadUnavailable as exc:
            raise CompletedResultUnavailable(self.attempt_id, exc) from exc

    def readback(self, destination):
        with self.runner.verify(self, self.attempt) as verified:
            return verified.readback(destination)

    def cleanup_inputs(self):
        """Delete only this staged copy after every referencing Pod is reclaimed."""
        with self.executor.store.lock:
            attempt = self.attempt
            if not attempt['cleanup_complete']:
                raise ClusterExecutionError('Remote inputs remain in use until reclamation is confirmed')
            payload = attempt['envelope']['payload']
            if payload.get("schema") == OBJECT_SCHEMA:
                return False
            subdirectory = payload['input_subdirectory']
            if self.executor.store.references_input_bundle(subdirectory, unreclaimed_only=True):
                raise ClusterExecutionError('Another remote attempt still references these input bytes')
            root = ordinary(Path(self.runner.configuration.controller_input_root), subdirectory, exists=False)
            if not root.exists():
                return False
            manifest, directory = bundle_inputs(payload, root)
            expected = {(directory / row['path']).relative_to(root).as_posix() for row in manifest['files']}
            if payload['schema'] == BUNDLE_SCHEMA:
                expected.add(MANIFEST_FILE)
            actual = set()
            for path in root.rglob('*'):
                if path.is_symlink() or not (path.is_dir() or path.is_file()):
                    raise ValueError('Staged input cleanup found an unowned entry')
                if path.is_file():
                    actual.add(path.relative_to(root).as_posix())
            if actual != expected:
                raise ValueError('Staged input cleanup inventory changed; preserve it for inspection')
            shutil.rmtree(root)
            return True


class RemoteWorkerRunner:
    def __init__(self, cluster_service):
        self.service = cluster_service
        self.executor = cluster_service.executor
        self.configuration = self.executor.configuration
        self.object_backed = getattr(self.configuration, "artifact_backend", "pvc") == "s3"
        if not self.object_backed and (not self.configuration.controller_input_root or not self.configuration.controller_output_root):
            raise ValueError('Automatic remote routes require explicit controller input/output PVC mounts')

    def accept_object_task(self, scope, run_id, handler, invocation, profile, inputs):
        """Persist a reserved request; the controller may bind its first attempt later."""
        request = self.freeze_object_request(handler, invocation, profile, inputs)
        receipt = self.executor.store.accept_task(scope, run_id, document_digest([scope, run_id]), request)
        return receipt["task_id"], request["payload"]["input_subdirectory"]

    def freeze_object_request(self, handler, invocation, profile, inputs):
        from .artifact_store.bundles import freeze_inputs
        payload = freeze_inputs(self.executor.artifacts, inputs, invocation,
                                storage_mib=profile.resources.ephemeral_storage_mib)
        return self.executor.frozen_request(handler=handler, payload=payload, profile_id=profile.id)

    def begin(self, scope, run_id, handler, invocation, *, inputs=None, route=None, profile=None):
        if profile is not None:
            from .configuration import ClusterProfile
            if not isinstance(profile, ClusterProfile):
                raise ValueError('Explicit execution profiles must come from trusted model routing')
            current = self.configuration.profiles.get(profile.id)
            if (current is None or current.sha256 != profile.sha256 or current.image != profile.image
                    or handler not in current.handlers):
                raise AttemptFenced('Selected model execution profile changed or does not authorize this handler')
            profile = current
        profile = profile or self.executor.resolve_profile(route or scope, handler)
        inputs = inputs or {}
        if not isinstance(inputs, dict) or len(inputs) > MAX_FILES:
            raise ValueError('Portable inputs must be a bounded mapping of relative files')
        from local_platform.persistence.business_queue import BusinessQueue
        store = self.executor.store
        queue = BusinessQueue(store) if callable(getattr(type(store), "unit_of_work", None)) else None
        if queue is not None:
            retained = queue.child(scope, run_id)
            if retained is not None:
                spec = json.loads(retained["spec"])
                expected = self.executor.frozen_request(
                    handler=handler, payload=dict(spec["payload"], invocation=invocation), profile_id=profile.id
                )
                if document_digest(expected) != document_digest(spec):
                    raise AttemptFenced("Recovered business invocation differs from its frozen request")
                return self._bound_handle(retained["id"], spec["payload"]["input_subdirectory"])
        with queue.reserve("task:" + scope, run_id, queue_wait_seconds=profile.budget("queue_wait_seconds", None)) if queue is not None else nullcontext():
            if self.object_backed:
                task_id, bundle = self.accept_object_task(scope, run_id, handler, invocation, profile, inputs)
                return self._bound_handle(task_id, bundle)
            return self._stage(scope, run_id, handler, invocation, inputs, profile)

    def _bound_handle(self, task_id, bundle):
        import time

        store = self.executor.store
        while True:
            if getattr(self.service, "detaching", False) is True:
                from local_platform.persistence.business_queue import ControllerDetached
                raise ControllerDetached()
            with store.unit_of_work(read_only=True) as work:
                task = work.tasks.get(task_id)
                if task["desired_state"] != "RUN" or task["status"] in {"EXPIRED", "FAILED", "CANCELLED"}:
                    raise AttemptFenced(task["stop_reason"] or "Business invocation is no longer authorized")
                if task["current_attempt_id"]:
                    attempt = store.get(task["current_attempt_id"])
                    directory = Path(self.configuration.controller_input_root) / bundle if not self.object_backed else None
                    return RemoteHandle(self, attempt, directory)
            time.sleep(min(1.0, max(.05, self.service.interval)))

    def _stage(self, scope, run_id, handler, invocation, inputs, profile):
        root = ordinary(Path(self.configuration.controller_input_root), '.')
        bundle = 'bundles/' + uuid.uuid4().hex
        directory = ordinary(root, bundle, exists=False)
        directory.mkdir(parents=True, mode=0o700)
        files = []
        submission_started = False
        try:
            data = directory / 'files'
            data.mkdir()
            for name, source in sorted(inputs.items()):
                relative(name)
                target = ordinary(data, name, exists=False)
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(source, bytes):
                    with target.open('xb') as stream:
                        stream.write(source)
                    identity = file_identity(target)
                else:
                    source = Path(source)
                    if source.is_symlink():
                        raise ValueError('Portable source files cannot be symbolic links')
                    identity = file_identity(source)
                    with source.open('rb') as original, target.open('xb') as copied:
                        shutil.copyfileobj(original, copied, length=1024**2)
                    if file_identity(source) != identity or file_identity(target) != identity:
                        raise ValueError('Portable source changed during staging')
                files.append({'path': name, **identity})
            manifest = {'schema': INPUT_SCHEMA, 'files': files, 'sha256': digest(files)}
            raw = canonical(manifest)
            if len(raw) > MAX_MANIFEST_BYTES:
                raise ValueError('Portable file manifest exceeds its byte budget')
            manifest_path = directory / MANIFEST_FILE
            manifest_path.write_bytes(raw)
            payload = {'schema': BUNDLE_SCHEMA, 'inputs': {'path': MANIFEST_FILE, **file_identity(manifest_path)},
                       'input_subdirectory': bundle, 'invocation': invocation}
            submission_started = True
            if getattr(self.service, "durable_dispatch", False) is True:
                request = self.executor.frozen_request(handler=handler, payload=payload, profile_id=profile.id)
                receipt = self.executor.store.accept_task(scope, run_id, document_digest([scope, run_id]), request)
                return self._bound_handle(receipt["task_id"], bundle)
            attempt = self.executor.submit(scope, run_id, handler=handler, payload=payload, profile_id=profile.id)
            return RemoteHandle(self, attempt, directory)
        except BaseException:
            # A receipt is committed before Kubernetes is contacted, even if its response is lost.
            try:
                if not submission_started or not self.executor.store.references_input_bundle(bundle):
                    shutil.rmtree(directory)
            except Exception:
                # Cleanup never replaces the submission error. Without proof that
                # no receipt references the bundle, its staged bytes are kept.
                logging.getLogger(__name__).exception('Staged input cleanup failed; keeping %s', bundle)
            raise

    def run(self, scope, run_id, handler, invocation, *, inputs=None, route=None, profile=None, timeout=None, cancelled=None):
        handle = self.begin(scope, run_id, handler, invocation, inputs=inputs, route=route, profile=profile)
        with ExitStack() as pending:
            try:
                result = handle.wait(timeout, cancelled)
                pending.callback(result.close)
            except TimeoutError:
                handle.cancel()
                try:
                    self.executor.wait(handle.attempt_id, timeout=self.configuration.termination_seconds + 10)
                except TimeoutError:
                    pass  # Reclamation continues in the background.
                raise
            finally:
                if handle.attempt['cleanup_complete']:
                    handle.cleanup_inputs()
            pending.pop_all()  # Transfer the result pin only after cleanup succeeds.
            return result

    def verify(self, handle, attempt, *, allow_failure=False):
        with ExitStack() as locks:
            result = self._verify(handle, attempt, allow_failure, locks)
            locks.pop_all()
            return result

    def _verify(self, handle, attempt, allow_failure, locks):
        handle.assert_current(require_completed=True, allow_terminal_failure=allow_failure)
        publication = attempt.get('result')
        published_only = getattr(self.executor, "reads_published_only", False) is True
        if not isinstance(publication, dict) or (not allow_failure and publication.get('status') != 'succeeded') or publication.get('cleanup_complete') is not True:
            raise ValueError('Remote attempt lacks an authenticated successful result')
        identity = {key: attempt[key] for key in ('scope', 'run_id', 'attempt_id', 'fencing_token', 'pod_uid')}
        if not identity['pod_uid']:
            raise ValueError('Remote attempt has no authenticated Pod identity')
        relative_output = '/'.join(str(identity[key]) for key in ('scope', 'run_id', 'attempt_id', 'pod_uid'))
        expected_worker_path = str(Path(self.configuration.output_root) / relative_output)
        if publication.get('output_directory') != expected_worker_path:
            raise ValueError('Remote result path differs from its attempt-private directory')
        pin = None
        objects = None
        directory = None
        if attempt["envelope"]["payload"].get("schema") == OBJECT_SCHEMA:
            from .artifact_store.cache import cache_root, pin_revision
            from .artifact_store.sealed_files import SealedFiles
            ref = publication.get("artifact_ref")
            candidate = None if published_only else handle.attempt_id
            if published_only and allow_failure and attempt["state"] == "failed":
                diagnostic = self.executor.store.failure_diagnostic(handle.attempt_id)
                if diagnostic and diagnostic["artifact_ref"] == ref:
                    candidate = handle.attempt_id
            fixed = self.executor.artifacts.resolve("default", ref, candidate=candidate)
            if fixed["sha256"] != publication.get("artifact_manifest_sha256"):
                raise ValueError("Worker object manifest differs from its authenticated completion")
            try:
                directory, pin = pin_revision(self.executor.artifacts, cache_root(self.executor.store.directory),
                                              "default", ref, fixed, candidate=candidate)
                locks.callback(pin.close)
            except OSError as error:
                if error.errno != errno.ENOSPC:
                    raise
                objects = SealedFiles(self.executor.artifacts.objects, fixed["files"])
                locks.callback(objects.close)
        else:
            directory = ordinary(Path(self.configuration.controller_output_root), 'attempts/' + attempt['attempt_id'] + '/' + relative_output)
        descriptor = publication.get('artifacts')
        if not isinstance(descriptor, dict) or descriptor.get('schema') != 'sim-platform-artifact-reference.v1':
            raise ValueError('Remote result lacks its bounded artifact manifest reference')
        manifest = _descriptor_json(directory, objects, descriptor, 'artifact-manifest.json', maximum=32 * 1024**2)
        if (not isinstance(manifest, dict) or set(manifest) != {'schema', *identity, 'files', 'size_bytes', 'sha256'}
                or manifest['schema'] != OUTPUT_SCHEMA or any(manifest[key] != value for key, value in identity.items())
                or digest({key: value for key, value in manifest.items() if key != 'sha256'}) != manifest['sha256']
                or descriptor.get('manifest_sha256') != manifest['sha256']):
            raise ValueError('Remote artifact manifest identity or digest differs')
        rows = manifest['files']
        if not isinstance(rows, list) or len(rows) > MAX_FILES or descriptor.get('file_count') != len(rows):
            raise ValueError('Remote artifact inventory exceeds its file budget')
        seen, total = set(), 0
        for row in rows:
            if not isinstance(row, dict) or set(row) != {'path', 'sha256', 'size_bytes'}:
                raise ValueError('Invalid remote artifact row')
            name = relative(row['path'])
            if name in seen or name == 'artifact-manifest.json':
                raise ValueError('Duplicate or recursive artifact manifest entry')
            seen.add(name)
            if objects:
                entry = objects.row(name)
                actual = {key: entry[key] for key in ('sha256', 'size_bytes')}
                if name != 'attempt-result.json':
                    objects.read_into(name)
            else:
                actual = file_identity(ordinary(directory, name))
            if actual != {key: row[key] for key in ('sha256', 'size_bytes')}:
                raise ValueError('Remote output content differs from its sealed artifact manifest')
            total += row['size_bytes']
        if attempt["envelope"]["payload"].get("schema") == OBJECT_SCHEMA:
            if {f["path"] for f in fixed["files"]} != seen | {"artifact-manifest.json"}:
                raise ValueError("Worker object revision contains files outside the sealed output")
        maximum = attempt['envelope']['requirements']['ephemeral_storage_mib'] * 1024**2
        if total != manifest['size_bytes'] or total > maximum:
            raise ValueError('Remote artifacts exceed their reserved storage budget')
        result_file = publication.get('result_file')
        result_limit = min(maximum, 32 * 1024**2)
        result = _descriptor_json(directory, objects, result_file, 'attempt-result.json', maximum=result_limit)
        if {key: result_file[key] for key in ('path', 'size_bytes', 'sha256')} not in rows:
            raise ValueError('Worker result is not part of the sealed artifact inventory')
        if not isinstance(result, dict) or (not allow_failure and result.get('status') != 'succeeded') or result.get('cleanup_complete') is not True:
            raise ValueError('Worker result did not complete its execution contract')
        commit = getattr(self.executor.store, "commit_verified_output", None)
        if (not published_only and commit is not None and attempt['state'] == 'succeeded'
                and publication.get('status') == 'succeeded' and result.get('status') == 'succeeded'):
            commit(handle.attempt_id, manifest, descriptor["sha256"])
        if (not published_only and allow_failure and attempt['state'] == 'failed' and not attempt['cancelled_at']
                and attempt["envelope"]["payload"].get("schema") == OBJECT_SCHEMA):
            if publication.get("status") != "failed" or result.get("status") != "failed":
                raise ValueError("Sealed worker failure differs from its authenticated outcome")
            self.executor.store.record_diagnostic(handle.attempt_id, manifest, descriptor["sha256"])
        return VerifiedRemoteResult(handle, attempt, result, directory, manifest, allow_failure, pin, objects)


class RemoteCoordinationLease:
    """Retain controller publication ownership without charging local compute.

    Every execution must go through ``run``. Local subprocess interfaces fail
    closed, so adding a cloud configuration cannot silently launch local work.
    """
    remote = True
    mode = 'cpu_shared'

    def __init__(self, capacity, scope, run_id, cancelled=None):
        self.capacity, self.scope, self.run_id = capacity, scope, run_id
        self.cancelled = cancelled
        self.id = 'remote-' + uuid.uuid4().hex
        self.runner = RemoteWorkerRunner(capacity.cluster_execution)
        self.handles = []
        self._verified_failed_handle = None
        self.released = False

    def _check_authority(self):
        if getattr(self.capacity, "public_admission", False) is True:
            self.capacity.check_writable()
        else:
            self.capacity.assert_owner()

    def _cancelled(self):
        return bool(self.cancelled() if callable(self.cancelled) else self.cancelled.is_set()) if self.cancelled else False

    def assert_current(self, *, failed_report=False):
        self._check_authority()
        if self.released:
            raise AttemptFenced('Controller task coordination has already ended')
        for handle in self.handles:
            if failed_report and handle is self._verified_failed_handle:
                with handle.ownership_guard():
                    attempt = handle.attempt
                    if attempt['state'] != 'failed' or attempt.get('cancelled_at'):
                        raise AttemptFenced('Failure report no longer belongs to an uncancelled failed attempt')
                    handle.assert_current(require_completed=True, allow_terminal_failure=True)
            else:
                handle.assert_current()
        return self

    def _child_name(self):
        from local_platform.persistence.business_queue import for_capacity
        queue = for_capacity(self.capacity)
        round_number = queue.work_round() if queue is not None else 1
        suffix = "" if round_number == 1 else "-round-" + str(round_number)
        return self.run_id + suffix + '-worker-' + str(len(self.handles) + 1)

    def has_frozen_child(self):
        from local_platform.persistence.business_queue import for_capacity
        queue = for_capacity(self.capacity)
        return bool(queue and queue.child(self.scope, self._child_name()))

    def run(self, handler, invocation, *, inputs=None, timeout=None, route=None, allow_failure=False):
        self.assert_current()
        if self._cancelled():
            raise InterruptedError('Remote task cancelled before submission')
        name = self._child_name()
        from local_platform.persistence.business_queue import for_capacity
        queue = for_capacity(self.capacity)
        task = queue.child(self.scope, name) if queue else None
        if task:
            # Resume the stored invocation. Elapsed transport budgets and checkpoint files
            # in the supervising process may have changed since the original grant.
            spec = json.loads(task["spec"])
            profile = self.runner.executor.resolve_profile(route or self.scope, handler)
            if spec["handler"] != handler or spec["profile_sha256"] != profile.sha256:
                raise AttemptFenced("Recovered worker profile differs from its accepted request")
            handle = self.runner._bound_handle(task["id"], spec["payload"]["input_subdirectory"])
        else:
            handle = self.runner.begin(self.scope, name, handler, invocation, inputs=inputs, route=route or self.scope)
        self.handles.append(handle)
        try:
            result = handle.wait(timeout=timeout, cancelled=self._cancelled, allow_failure=allow_failure)
        except TimeoutError:
            handle.cancel()
            terminal = self.runner.executor.wait(handle.attempt_id,
                timeout=self.runner.configuration.termination_seconds + 10)
            if not allow_failure:
                raise
            result = self.runner.verify(handle, terminal, allow_failure=True)
        try:
            result.assert_current()
            if allow_failure and result.attempt['state'] == 'failed' and not result.attempt.get('cancelled_at'):
                self._verified_failed_handle = handle
            return result
        except BaseException:
            result.close()
            raise

    def child_environment(self, environment=None):
        raise RuntimeError('Cluster route cannot execute a local worker; use its portable remote handler')

    @property
    def pass_fds(self):
        raise RuntimeError('Local lease descriptors cannot be passed across cluster nodes')

    def release(self, outcome='completed'):
        if self.released:
            return False
        self._check_authority()
        for handle in self.handles:
            if not handle.attempt['cleanup_complete']:
                raise ClusterExecutionError('Remote child reclamation is not confirmed; retain controller ownership')
        for handle in self.handles:
            handle.cleanup_inputs()
        self.released = True
        return True

    def __enter__(self):
        return self.assert_current()

    def __exit__(self, exc_type, exc, traceback):
        from local_platform.persistence.business_queue import ControllerDetached
        if not isinstance(exc, ControllerDetached):
            self.release('failed' if exc_type else 'completed')
