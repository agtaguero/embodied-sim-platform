"""Whole native LIBERO sequences on the shared execution lifecycle."""
from local_platform.native.execution_service import NativeExecutionService
from ..vla.control import owns_model
from .contract import PROTOCOL_ID, PROFILE, RETRY, execution_contract
from .models import ExecutionCreate, RunBudget
from .native import SCHEMA, checkpoint_suites
from .preflight import freeze
from .process import execute


class LiberoExecutionService(NativeExecutionService):
    namespace, source, label, id_prefix = 'libero', 'libero_native', 'LIBERO', 'lbr-'
    protocol_ids, profile = {PROTOCOL_ID}, PROFILE
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule, starting_phase = RETRY, 'loading_policy'

    def models(self):
        return [{'id': row['id'], 'name': row['name'], 'algorithm': row['algorithm'],
                 'status': row['status'], 'execution_profile': PROFILE,
                 'supported_suites': checkpoint_suites(row['algorithm']),
                 'native_validation_status': 'NOT_VERIFIED',
                 'readiness_scope': 'checkpoint_forward_only_current_identity_checked_at_preflight'}
                for row in self.manager.models.list() if owns_model(row)]

    def identity(self, plan, preflight):
        return {'model_id': preflight['model_id'], 'protocol_id': plan['protocol']['id']}

    def freeze(self, plan, streams, inputs):
        return freeze(self.project, self.manager.models, plan, inputs['model_id'])

    def run_fields(self, stream, execution):
        return {'benchmark_id': 'libero', 'backend_id': 'mujoco', 'task_id': stream['task_ids'][0],
                'model_id': execution['model_id']}

    def progress(self, result):
        return {'evaluated_cases': result.get('completed_cases', 0), 'metrics': result.get('metrics', {}),
                'execution_errors': result.get('execution_errors', 0)}

    def video_artifact(self, case, camera):
        return case.get('video') if camera == 'agentview' else None

    def execute_native(self, run, value, stream, output, **supervision):
        preflight = value['preflight']
        config = {'schema': SCHEMA, 'inputs': preflight['inputs'], 'seed': stream['eval_seed'],
                  'episodes_per_task': stream['episodes_per_task'], 'episodes': stream['requested_cases'],
                  'max_steps': stream['max_steps'], 'use_mp': stream['use_mp'], 'num_procs': stream['num_procs'],
                  'capture_video': True, 'run_id': run['id']}
        spec = {'project': str(self.project), 'cwd': str(output), 'configuration': config,
                'model': preflight['model'], 'ffmpeg': preflight['ffmpeg']}
        return execute(spec, **run['_libero_budget'], **supervision)
