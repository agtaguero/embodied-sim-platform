"""Whole native LIBERO sequences on the shared execution lifecycle."""
from local_platform.native.execution_service import NativeExecutionService
from ..vla.catalog import owns_model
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
        return freeze(self.project, self.manager.models, plan, inputs['model_id'], getattr(self, 'simulator', None))

    def prepare_inputs(self, plan, streams, request):
        return freeze(self.project, self.manager.models, plan, request['model_id'], getattr(self, 'simulator', None), False)

    def run_fields(self, stream, execution):
        return {'benchmark_id': 'libero', 'backend_id': 'mujoco', 'task_id': stream['task_ids'][0],
                'model_id': execution['model_id']}

    def progress(self, result):
        return {'evaluated_cases': result.get('completed_cases', 0), 'metrics': result.get('metrics', {}),
                'task_metrics': result.get('task_metrics', []),
                'execution_errors': result.get('execution_errors', 0)}

    def aggregate(self, value):
        # Full default scores require all four suites, including successful
        # publication and resource cleanup. A completed subset is still a subset.
        complete = value['results_complete']
        full = complete and value['protocol_id'] == PROTOCOL_ID and value['classification'] == 'complete'
        streams = value['streams']
        value['suite_metrics'] = [{'suite': row.get('suite', row['configuration_id']),
            'eval_seed': row['eval_seed'], 'requested_cases': row['requested_cases'],
            'completed_cases': row['evaluated_cases'],
            'success': row['metrics'].get('success') if row['results_complete'] else None,
            'tasks': row['task_metrics']} for row in streams]
        value['default_score_complete'] = full
        value['metrics'] = ({'success': sum(row['metrics']['success'] for row in streams) / 4}
                            if full else {})
        value['metric_scope'] = 'four_suite_mean' if full else 'incomplete_or_selected_cases_only'
        return value

    def video_artifact(self, case, camera):
        return case.get('video') if camera == 'agentview' else None

    def execute_native(self, run, value, stream, output, **supervision):
        preflight = value['preflight']
        config = {'schema': SCHEMA, 'inputs': {'source': preflight['inputs']['source'],
                    'tasks': [row for row in preflight['inputs']['tasks'] if row['task_id'] in stream['task_ids']]}, 'seed': stream['eval_seed'],
                  'episodes_per_task': stream['episodes_per_task'], 'episodes': stream['requested_cases'],
                  'max_steps': stream['max_steps'], 'environment_seed': stream['environment_seed'],
                  'capture_video': True, 'run_id': run['id']}
        spec = {'project': str(self.project), 'cwd': str(output), 'configuration': config,
                'model': preflight['model'], 'ffmpeg': preflight['ffmpeg']}
        return execute(spec, simulator=getattr(self, 'simulator', None), **run['_libero_budget'], **supervision)
