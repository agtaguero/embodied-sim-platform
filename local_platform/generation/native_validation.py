"""Current-worktree native acceptance, backed by an official readable export.

Records live in the service data root, never in the shared source gate. The
catalog checks the record and its retained export bytes before granting admission.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path

from fastapi import HTTPException

from .acceptance import NATIVE_POLICY, evidence_meets_minimum
from .export_identity import verify_code_identity
from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_json, read_manifest
from local_platform.native.content import digest, file_digest, safe_path


def index_path(data_root, recipe_id):
    name = hashlib.sha256(recipe_id.encode()).hexdigest() + '.json'
    return safe_path(Path(data_root) / 'generation/native-validations', name)


def evidence_context(data_root):
    """Small index bytes invalidate display snapshots; payloads are checked by the loader."""
    directory = Path(data_root) / 'generation/native-validations'
    result = {}
    for path in sorted(directory.glob('*.json')):
        path = safe_path(directory, path.name)
        result[path.name] = file_digest(path)
        try:
            index = read_json(path)
            record_path = safe_path(Path(data_root) / 'generation/native-validation-records', index['job_id'] + '.json')
            result[path.name + ':record'] = file_digest(record_path)
            record = read_json(record_path)
            for label, artifact in (
                ('dataset', safe_path(Path(data_root) / 'datasets', record['dataset_id'] + '/manifest.json')),
                ('export', safe_path(Path(data_root) / 'generation/exports', record['export']['id'] + '.zip')),
                ('export_metadata', safe_path(Path(data_root) / 'generation/exports', record['export']['id'] + '.json')),
            ):
                info = artifact.stat()
                result[path.name + ':' + label] = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        except (OSError, ValueError, KeyError, TypeError):
            result[path.name + ':missing_or_invalid'] = True
    return result


def read_evidence(data_root, recipe_id, identity_sha256=None, *, job_id=None):
    """None means absent; an invalid local record must not revive a legacy gate."""
    root = Path(data_root) / 'generation'
    path = index_path(data_root, recipe_id) if job_id is None else safe_path(root / 'native-validation-records', job_id + '.json')
    if not path.exists():
        return None
    try:
        index = read_json(path) if job_id is None else {'job_id':job_id}
        record = read_json(safe_path(root / 'native-validation-records', index['job_id'] + '.json'))
        if not isinstance(record, dict):
            return {}
        if (record.get('schema_version') != 'native-generation-validation.v1'
                or record.get('sha256') != digest({k:v for k,v in record.items() if k != 'sha256'})
                or (job_id is None and record['sha256'] != index.get('record_sha256'))
                or record['job_id'] != index['job_id'] or record['recipe_id'] != recipe_id
                or not evidence_meets_minimum(record)):
            return {}
        if identity_sha256 is not None and record['identity_sha256'] != identity_sha256:
            return {}  # No need to read old payloads for an obsolete execution identity.
        verify_code_identity(record['export']['verification']['export_code_sha256'])
        manifest = read_manifest(safe_path(Path(data_root) / 'datasets', record['dataset_id']))
        export = record['export']
        metadata = read_json(safe_path(root / 'exports', export['id'] + '.json'))
        archive = safe_path(root / 'exports', export['id'] + '.zip')
        if (manifest['sha256'] != record['dataset_sha256']
                or manifest.get('generation_id') != record['job_id']
                or manifest.get('plan_sha256') != record['plan_sha256']
                or digest(metadata) != export['metadata_sha256']
                or metadata.get('verification') != export['verification']
                or file_digest(archive) != export['sha256']):
            return {}
        return record
    except (OSError, ValueError, KeyError, TypeError):
        return {}


class NativeValidationMixin:
    def _publish_native_validation(self, record):
        # Caller owns the service lock. Per-job evidence is immutable; a retry
        # can finish an interrupted index/job-summary write without exporting again.
        records = self.root / 'native-validation-records'
        records.mkdir(exist_ok=True)
        path = safe_path(records, record['job_id'] + '.json')
        if path.exists():
            if read_json(path) != record:
                raise HTTPException(409, '已有验收记录不同，请提交新的原生验收作业')
        else:
            atomic_json(path, record)
        atomic_json(index_path(self.manager.directory, record['recipe_id']),
                    {'job_id':record['job_id'], 'record_sha256':record['sha256']})
        self._update(record['job_id'], native_validation={key:record[key] for key in
            ('status','accepted_episodes','target_episodes','recorded_at','dataset_id')})

    def finalize_native_validation(self, job_id):
        # A dataset export lease prevents deletion throughout audit and publication;
        # expensive CPU work does not hold the supervisor's lock.
        with self.lock:
            if not hasattr(self, '_validation_jobs'):
                self._validation_jobs = set()
            if job_id in self._validation_jobs:
                raise HTTPException(409, '该作业的官方导出与验收登记正在执行')
            job = self.job(job_id)
            if job['status'] not in {'succeeded', 'partial'} or not job.get('dataset_id'):
                raise HTTPException(409, '需要已结束且含合格成功轨迹的原生验收作业')
            if job_id in self.executing or job_id in self.processes:
                raise HTTPException(409, '原生作业仍在收尾，请稍后登记验收')
            plan = self.plan(job['plan_id'])
            if plan['request'].get('purpose') != 'NATIVE_VALIDATION':
                raise HTTPException(409, '只有显式提交的原生验收作业可登记当前能力证据')
            lease = self._export_lease(job['dataset_id'])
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
            completion = read_json(self._job_dir(job_id) / 'completion.json')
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
            if getattr(self.manager, 'cluster_execution', None) is not None:
                if self.dataset_assets is None:
                    raise HTTPException(409, '云端原生验收需要已连接的托管数据检查服务')
                inspection, inspection_receipt = self.dataset_assets._remote_inspect(manifest['id'], manifest['sha256'])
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
            existing = read_evidence(self.manager.directory, plan['recipe']['id'], plan['recipe']['identity_sha256'], job_id=job_id)
            if existing is not None:
                if not existing:
                    raise HTTPException(409, '已有验收证据无法读回，请提交新的原生验收作业')
                verify_inputs = self._prepare_plan_verification(plan)
                with self.lock:
                    verify_inputs()
                    if inspection_receipt is not None:
                        self.dataset_assets._sealed_inspection(manifest['id'], manifest['sha256'], inspection_receipt)
                    self._publish_native_validation(existing)
                return existing
            exported = self.export_training_dataset(job['dataset_id'], {'format':'lerobot_v3'})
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
                self._publish_native_validation(record)
            return record
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise HTTPException(409, '原生验收登记失败：' + str(exc)) from exc
        finally:
            lease.__exit__(None, None, None)
            with self.lock:
                self._validation_jobs.discard(job_id)
