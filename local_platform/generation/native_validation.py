"""Current-worktree native acceptance, backed by an official readable export.

Records live in the service data root, never in the shared source gate. The
catalog checks the record and its retained export bytes before granting admission.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path

from fastapi import HTTPException

from .acceptance import NATIVE_POLICY, evidence_meets_minimum, native_result_verified
from .export_identity import verify_code_identity
from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_json
from local_platform.data_assets.manifest import read_manifest
from local_platform.execution_errors import VersionReadUnavailable
from local_platform.native.content import digest, file_digest, safe_path
from local_platform.persistence.controller_lease import ControllerTermLost
from local_platform.read_cache import ReadCache, file_stamp


_DISPLAY_RECEIPTS = ReadCache(max_entries=2048, max_bytes=4 * 1024**2,
    weight=lambda entry: len(entry[0]) + sum(len(name.encode()) for name in entry[1]), max_loaders=None)


def index_name(recipe_id):
    return hashlib.sha256(recipe_id.encode()).hexdigest() + '.json'


def index_path(data_root, recipe_id):
    return safe_path(Path(data_root) / 'generation/native-validations', index_name(recipe_id))


def release_index_path(data_root, recipe_id, identity):
    return safe_path(Path(data_root) / 'generation/native-release-validations', digest([recipe_id, identity]) + '.json')


def _display_receipt(path, *, index):
    stamp = file_stamp(path)

    def load():
        value = read_json(path)
        references = (value['job_id'],) if index else (value['dataset_id'], value['export']['id'])
        if not all(isinstance(name, str) for name in references):
            raise ValueError('Invalid native validation artifact reference')
        if file_stamp(path) != stamp:
            raise ValueError('Native validation record changed while reading')
        return digest(value), references

    return _DISPLAY_RECEIPTS.get((path, stamp, index), load)


def evidence_context(data_root):
    """Fingerprint each index, its record and its retained artifacts for display."""
    root = Path(data_root)
    directory = root / 'generation/native-validations'
    result = {}
    for path in sorted(directory.glob('*.json')):
        artifacts = {}
        try:
            artifacts['index'], (job,) = _display_receipt(safe_path(directory, path.name), index=True)
            record = safe_path(root / 'generation/native-validation-records', job + '.json')
            artifacts['record'], (dataset, export) = _display_receipt(record, index=False)
            for label, parent, name in (
                ('dataset', 'datasets', dataset + '/manifest.json'),
                ('export', 'generation/exports', export + '.zip'),
                ('export_metadata', 'generation/exports', export + '.json'),
            ):
                artifacts[label] = file_stamp(safe_path(root / parent, name))
        except (OSError, ValueError, KeyError, TypeError):
            artifacts['missing_or_invalid'] = True
        result[path.name] = digest(artifacts)
    return result


def read_evidence(data_root, recipe_id, identity_sha256=None, **options):
    """None means absent; an invalid local record must not revive a legacy gate."""
    return inspect_evidence(data_root, recipe_id, identity_sha256, **options)[0]


def inspect_evidence(data_root, recipe_id, identity_sha256=None, *, job_id=None, records=None,
                     domain_files=None, published=False, release_target=None, export_code_sha256=None):
    """Return only admissible evidence and a public explanation for rejected local records."""
    root = Path(data_root) / 'generation'
    invalid = '原生验收记录、数据集或导出包缺失或校验失败，请核对验收文件。'
    changed_export = '历史验收使用的 LeRobot 导出代码已变化，请重新进行原生验收并完成官方导出读回。'

    def retained(path):
        if records is not None and records.exists(path):
            return records.read(path)
        if domain_files is not None and not domain_files.hydrate(path):
            raise FileNotFoundError(path.name)
        if not path.exists():
            raise FileNotFoundError(path.name)
        return read_json(path)

    try:
        path = index_path(data_root, recipe_id)
        if published and release_target and job_id is None:
            # The global index follows the last validated recipe. Each exact
            # version retains its own qualification when another version runs.
            exact = release_index_path(data_root, recipe_id, identity_sha256)
            if records.exists(exact):
                path = exact
            else:
                job_id = records.database.native_validation_for_release(release_target)
        if job_id is not None:
            path = safe_path(root / 'native-validation-records', job_id + '.json')
        try:
            first = retained(path)
        except FileNotFoundError:
            return None, ''
        index = first if job_id is None else {'job_id':job_id}
        record = retained(safe_path(root / 'native-validation-records', index['job_id'] + '.json')) if job_id is None else first
        if not isinstance(record, dict):
            return {}, invalid
        if (record.get('schema_version') != 'native-generation-validation.v1'
                or record.get('sha256') != digest({k:v for k,v in record.items() if k != 'sha256'})
                or (job_id is None and record['sha256'] != index.get('record_sha256'))
                or record['job_id'] != index['job_id'] or record['recipe_id'] != recipe_id
                or record.get('acceptance_policy') != NATIVE_POLICY):
            return {}, invalid
        if not evidence_meets_minimum(record):
            # Early workbench receipts predate the export code binding. A malformed
            # digest or an unverified readback is still a damaged receipt.
            if native_result_verified(record) and 'export_code_sha256' not in record['export']['verification']:
                return {}, '历史验收未记录 LeRobot 导出代码版本，请重新进行原生验收并完成官方导出读回。'
            return {}, invalid
        recorded_export = record['export']['verification']['export_code_sha256']
        if identity_sha256 is not None and record['identity_sha256'] != identity_sha256:
            # Explain obsolete evidence without reading old datasets or exports.
            if export_code_sha256 is not None and recorded_export != export_code_sha256:
                return {}, changed_export
            return {}, '历史验收与当前配方、代码或运行环境不匹配，请重新进行原生验收并完成官方导出读回。'
        try:
            verify_code_identity(recorded_export)
        except ValueError:
            return {}, changed_export
        dataset = safe_path(Path(data_root) / 'datasets', record['dataset_id'])
        if domain_files is not None and not domain_files.hydrate(dataset / 'manifest.json'):
            return {}, invalid
        manifest = read_manifest(dataset)
        export = record['export']
        metadata = retained(safe_path(root / 'exports', export['id'] + '.json'))
        archive = safe_path(root / 'exports', export['id'] + '.zip')
        if (manifest['sha256'] != record['dataset_sha256']
                or manifest.get('generation_id') != record['job_id']
                or manifest.get('plan_sha256') != record['plan_sha256']
                or not isinstance(metadata, dict) or digest(metadata) != export['metadata_sha256']
                or metadata.get('verification') != export['verification']):
            return {}, invalid
        if published:
            if not domain_files.confirms(archive, export['sha256']):
                return {}, invalid
        else:
            if domain_files is not None and not domain_files.hydrate(archive):
                return {}, invalid
            if not archive.is_file() or file_digest(archive) != export['sha256']:
                return {}, invalid
        return record, ''
    except VersionReadUnavailable:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        return {}, invalid


def service_evidence(service, recipe_id, identity, *, job_id=None, release_target=None):
    options = {"job_id": job_id} if job_id is not None else {}
    files = getattr(service, "domain_files", None)
    if files is not None:
        options.update(records=service.records, domain_files=files,
                       published=job_id is None and getattr(service, "releases", None) is not None,
                       release_target=release_target)
    return read_evidence(service.manager.directory, recipe_id, identity, **options)


class NativeValidationMixin:
    def _publish_native_validation(self, record, registration_id=None):
        # Caller owns the service lock. Per-job evidence is immutable; a retry
        # can finish an interrupted index/job-summary write without exporting again.
        records = self.root / 'native-validation-records'
        records.mkdir(exist_ok=True)
        path = safe_path(records, record['job_id'] + '.json')
        index = index_path(self.manager.directory, record['recipe_id'])
        pointer = {'job_id':record['job_id'], 'record_sha256':record['sha256']}
        summary = {key: record[key] for key in
                   ('status', 'accepted_episodes', 'target_episodes', 'recorded_at', 'dataset_id')}
        summary['export_id'] = record['export']['id']
        if getattr(self, "domain_files", None) is not None:
            with self.records.transaction():
                if self.records.exists(path):
                    previous = self.records.read(path)
                elif self.domain_files.hydrate(path):
                    previous = read_json(path)
                else:
                    previous = None
                if previous is not None and previous != record:
                    raise HTTPException(409, '已有验收记录不同，请提交新的原生验收作业')
                self.records.write(path, record)
                self.records.write(index, pointer)
                if getattr(self, 'releases', None) is not None:
                    self.records.write(release_index_path(self.manager.directory, record['recipe_id'],
                                                          record['identity_sha256']), pointer)
                self._update(record['job_id'], native_validation=summary)
                if registration_id is not None:
                    self.validation_requests.complete(registration_id, record['job_id'])
            return
        if path.exists():
            if read_json(path) != record:
                raise HTTPException(409, '已有验收记录不同，请提交新的原生验收作业')
        else:
            atomic_json(path, record)
        atomic_json(index, pointer)
        self._update(record['job_id'], native_validation=summary)

    def validation_job(self, job_id):
        job = self.job(job_id)
        if job['status'] not in {'succeeded', 'partial'} or not job.get('dataset_id'):
            raise HTTPException(409, '需要已结束且含合格成功轨迹的原生验收作业')
        plan = self.plan(job['plan_id'])
        if plan['request'].get('purpose') != 'NATIVE_VALIDATION':
            raise HTTPException(409, '只有显式提交的原生验收作业可登记当前能力证据')
        return job, plan

    def finalize_native_validation(self, job_id, *, registration_id=None):
        # A dataset export lease prevents deletion throughout audit and publication;
        # expensive CPU work does not hold the supervisor's lock.
        with self.lock:
            if not hasattr(self, '_validation_jobs'):
                self._validation_jobs = set()
            if job_id in self._validation_jobs:
                raise HTTPException(409, '该作业的官方导出与验收登记正在执行')
            job, plan = self.validation_job(job_id)
            if job_id in self.executing or job_id in self.processes:
                raise HTTPException(409, '原生作业仍在收尾，请稍后登记验收')
            # The remote inspector verifies the payload outside the supervisor lock.
            remote = getattr(self.manager, "cluster_execution", None) is not None
            lease = self._export_lease(job['dataset_id'], manifest_only=remote)
            directory = lease.__enter__()
            self._validation_jobs.add(job_id)
        try:
            self._verify_plan(plan)
            manifest = read_manifest(directory)
            if (manifest.get('purpose') != 'NATIVE_VALIDATION'
                    or manifest.get('generation_id') != job_id
                    or manifest.get('plan_sha256') != plan['sha256']
                    or manifest.get('recipe_id') != plan['recipe']['id']
                    or manifest.get('execution') != plan['execution']
                    or manifest.get('quality_origin') != 'native_generation'
                    or manifest.get('native_success_verified') is not True
                    or manifest.get('accepted_episodes') != job['accepted_episodes']):
                raise HTTPException(409, '原生验收作业与发布数据身份不一致')
            completion_path = self._job_dir(job_id) / 'completion.json'
            files = getattr(self, "domain_files", None)
            record_path = self._resource("job-completions", job_id)
            if files is not None and self.records.exists(record_path):
                completion = self.records.read(record_path)
            else:
                if files is not None and not files.hydrate(completion_path):
                    raise HTTPException(409, '原生验收缺少执行完成记录')
                completion = read_json(completion_path)
            if not isinstance(completion, dict):
                raise HTTPException(409, '原生验收完成记录无效')
            if (completion.get('plan_sha256') != plan['sha256']
                    or type(completion.get('worker_returncode')) is not int
                    or type(completion.get('interrupted')) is not bool
                    or self._completion_status(manifest, completion) != job['status']
                    or completion.get('error') != job.get('error')
                    or completion.get('stopped_reason') != job.get('stopped_reason')
                    or completion.get('counts') != self._counts(self._candidates(job_id))):
                raise HTTPException(409, '原生验收缺少一致的执行完成记录')
            inspection_receipt = None
            if remote:
                if self.dataset_assets is None:
                    raise HTTPException(409, '云端原生验收需要已连接的托管数据检查服务')
                inspection, inspection_receipt = self.dataset_assets.validation_inspection(
                    manifest['id'], manifest['sha256'], registration_id)
                if inspection[0] != manifest:
                    raise HTTPException(409, '远端数据检查与原生验收清单不一致')
                episode_metadata = inspection[2]
            else:
                episode_metadata = (metadata for metadata, _ in iter_episodes(directory, manifest))
            frames = 0
            state_only = plan['recipe'].get('replay_preset', {}).get('obs_mode') == 'state'
            for metadata in episode_metadata:
                if (metadata['quality'].get('accepted') is not True
                        or metadata['quality'].get('native_success') is not True
                        or metadata['task_id'] != plan['recipe']['task_id']):
                    raise HTTPException(409, '验收数据含未通过原生成功判定的轨迹')
                if state_only:
                    observations = {k for k in metadata['arrays'] if k.startswith('obs__')}
                    shape = metadata['arrays'].get('obs__policy_state', {}).get('shape', [])
                    if (metadata['profile'].get('observation_mode') != 'state'
                            or observations != {'obs__policy_state'}
                            or len(shape) != 2 or shape[0] != metadata['T'] + 1 or shape[1] < 1):
                        raise HTTPException(409, '状态观测配方缺少逐帧策略状态向量')
                frames += metadata['T']
            existing = service_evidence(self, plan['recipe']['id'], plan['recipe']['identity_sha256'], job_id=job_id)
            if existing is not None:
                if not existing:
                    raise HTTPException(409, '已有验收证据无法读回，请提交新的原生验收作业')
                verify_inputs = self._prepare_plan_verification(plan)
                with self.lock:
                    verify_inputs()
                    if inspection_receipt is not None:
                        self.dataset_assets._sealed_inspection(manifest['id'], manifest['sha256'], inspection_receipt)
                    self._publish_native_validation(existing, registration_id)
                return existing
            # The durable parent can reattach to its original K3s child after a
            # controller handover, including a completed but unpublished export.
            options = {'export_id': 'export-' + digest(registration_id)[:32]} if registration_id else {}
            exported = self.export_training_dataset(job['dataset_id'], {'format':'lerobot_v3'}, **options)
            verification = exported.get('verification', {})
            if (verification.get('verified') is not True or verification.get('lerobot_version') != '0.4.4'
                    or verification.get('export_code_sha256') != plan['execution']['lerobot_export_code_sha256']
                    or verification.get('episodes') != manifest['accepted_episodes']
                    or verification.get('frames') != frames
                    or exported['dataset_sha256'] != manifest['sha256']):
                raise HTTPException(409, '官方 LeRobot 写入读回结果与原生轨迹不一致')
            archive, export_metadata = self.training_export(exported['id'])
            count, target = manifest['accepted_episodes'], plan['request']['target_episodes']
            reached = count >= target
            record = {
                'schema_version':'native-generation-validation.v1', 'acceptance_policy':NATIVE_POLICY,
                'validation_scope':'native_workbench', 'native_execution_performed':True,
                'status':'passed' if reached else 'accepted_partial', 'minimum_successful_episodes':1,
                'accepted_episodes':count, 'target_episodes':target, 'target_reached':reached,
                'quantity_shortfall':None if reached else {'actual':count,'target':target,
                    'reason':job.get('stopped_reason') or job.get('error') or 'target_not_reached'},
                'recipe_id':plan['recipe']['id'], 'identity_sha256':plan['recipe']['identity_sha256'],
                'plan_sha256':plan['sha256'], 'worker_code_sha256':plan['worker_code_sha256'],
                'job_id':job_id, 'job_status':job['status'], 'stopped_reason':job.get('stopped_reason'),
                'execution_error':job.get('error'), 'worker_returncode':completion.get('worker_returncode'),
                'dataset_id':manifest['id'], 'dataset_sha256':manifest['sha256'],
                'export':{'id':exported['id'],'sha256':file_digest(archive),
                    'metadata_sha256':digest(export_metadata),'verification':verification},
                'recorded_at':datetime.now(timezone.utc).isoformat(),
            }
            if state_only:
                record['state_observation'] = 'obs__policy_state'
            if not evidence_meets_minimum(record):
                raise HTTPException(409, '原生验收证据不完整')
            verify_inputs = self._prepare_plan_verification(plan)  # Recheck identity after the export.
            with self.lock:
                verify_inputs()
                if inspection_receipt is not None:
                    self.dataset_assets._sealed_inspection(manifest['id'], manifest['sha256'], inspection_receipt)
                if self.dataset(job['dataset_id'])['sha256'] != manifest['sha256']:
                    raise HTTPException(409, '验收期间数据集身份已改变')
                record['sha256'] = digest(record)
                self._publish_native_validation(record, registration_id)
            return record
        except (VersionReadUnavailable, ControllerTermLost):
            raise
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise HTTPException(409, '原生验收登记失败：' + str(exc)) from exc
        finally:
            lease.__exit__(None, None, None)
            with self.lock:
                self._validation_jobs.discard(job_id)
