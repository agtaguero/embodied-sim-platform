"""Original RoboCasa task sequences with shared queue, history and evidence."""
import json
import subprocess

from ..evaluation_protocols import digest, get_protocol
from local_platform.native.execution_service import NativeExecutionService
from local_platform.native.serial_identity import serial_identity
from local_platform.native.input_identity import driver_identity, file_identity
from local_platform.native.environment import process_environment
from local_platform.native.source_identity import execution_sources
from .contract import DEFAULT_PROTOCOL, PROTOCOL_IDS, PROFILE, RETRY, execution_contract
from .models import ExecutionCreate, RunBudget
from .process import execute, reap_policy


def implementation_sources():
    """Native and policy execution are both bound directly into this serial preflight."""
    names = ['local_platform/robocasa_serial/' + name for name in
             ('contract.py', 'models.py', 'service.py', 'process.py', 'results.py', 'worker.py', 'probe.py')]
    names += ['local_platform/' + name for name in ('robocasa_execution/reference.py',
              'robocasa_execution/native_input.py', 'robocasa_assets.py', 'native/execution_service.py', 'native/policy_invocation.py',
              'native/processes.py', 'native/input_identity.py', 'native/input_stamp.py', 'runtime_paths.py')]
    names.extend(("local_platform/robocasa_execution/policy.py", "local_platform/native/paired_stdio.py"))
    return execution_sources([*names, 'config/runtime-specs/robocasa/assets.json'])


ASSET_PROBE_TIMEOUT_SECONDS = 900


class RoboCasaSerialService(NativeExecutionService):
    namespace, source, label, id_prefix = 'robocasa_serial', 'robocasa_serial_native', 'RoboCasa', 'rcs-'
    protocol_ids, profile = PROTOCOL_IDS, PROFILE
    Create, Budget = ExecutionCreate, RunBudget
    contract = staticmethod(execution_contract)
    retry_rule, starting_phase = RETRY, 'loading_policy'

    def __init__(self, manager, plans, registry, **kwargs):
        self.registry = registry
        super().__init__(manager, plans, **kwargs)

    def models(self):
        return [self.registry.catalog()]

    def identity(self, plan, preflight):
        return {**serial_identity(self.namespace, preflight), "protocol_id": plan["protocol"]["id"]}

    def prepare_inputs(self, plan, streams, inputs):
        return self._inspect(plan, streams, inputs, manifest_only=True)

    def freeze(self, plan, streams, inputs):
        return self._inspect(plan, streams, inputs, manifest_only=False)

    def _inspect(self, plan, streams, inputs, *, manifest_only):
        binding = self.registry.binding(inputs['model_id'])
        argv = [binding['native_python'], '-m', 'local_platform.robocasa_serial.probe',
                '--source', binding['native_source'], '--split', streams[0]['split']]
        if manifest_only:
            argv.append('--manifest-only')
        for config in plan['configurations']:
            argv.extend(('--task', config['task_id']))
        for stream in streams:
            argv.extend(('--seed', str(stream['eval_seed'])))
        try:
            probe = subprocess.run(argv, cwd=self.project, env=process_environment(binding),
                                   capture_output=True, text=True, timeout=ASSET_PROBE_TIMEOUT_SECONDS, check=True)
        except subprocess.TimeoutExpired as error:
            raise ValueError(f'RoboCasa 原生身份预检超过 {ASSET_PROBE_TIMEOUT_SECONDS} 秒，尚未完成资产核验') from error
        except subprocess.CalledProcessError as error:
            raise ValueError('RoboCasa 原生身份预检失败：' + error.stderr[-2000:]) from error
        if len(probe.stdout) > 64 * 1024**2:
            raise ValueError('Native identity probe exceeds its byte budget')
        identities = json.loads(probe.stdout)
        if set(identities) != {str(row['eval_seed']) for row in streams}:
            raise ValueError('Native identity probe seed coverage differs')
        bind_manifest = manifest_only or inputs.get('asset_scope') == 'pinned_manifest'
        for stream in streams:
            native = identities[str(stream['eval_seed'])]
            if (native.get('schema') != 'robocasa-official-sequence-runtime.v2'
                    or native.get('tasks') != [{'task_id': task['task_id'], 'horizon': task['max_steps']}
                                                for task in stream['tasks']]
                    or native.get('split') != stream['split']
                    or native.get('gym_kwargs') != {'split': stream['split'], 'seed': stream['eval_seed']}):
                raise ValueError('Native task identity differs from the frozen sequence')
            if bind_manifest:
                assets = native.get('assets')
                bytes_required = not manifest_only
                if not isinstance(assets, dict) or assets.pop('assets_verified', None) is not bytes_required:
                    raise ValueError('Native asset check did not complete at the requested scope')
        ffmpeg = self.project / '.runtimes/tools/bin/ffmpeg'
        paths = implementation_sources()
        value = {'schema': 'robocasa-native-sequence-preflight.v1', 'model_id': inputs['model_id'],
                 **({'asset_scope': 'pinned_manifest'} if bind_manifest else {}),
                 'binding': binding, 'native': identities, 'protocol_sha256': get_protocol(plan['protocol']['id'])['sha256'],
                 'ffmpeg': {'path': str(ffmpeg), 'identity': file_identity(ffmpeg)},
                 'driver': driver_identity(), 'implementation': {name: file_identity(self.project / name) for name in paths},
                 'official_score_available': False}
        return {**value, 'sha256': digest(value)}

    def run_fields(self, stream, execution):
        return {'benchmark_id': 'robocasa', 'backend_id': 'mujoco', 'task_id': stream['tasks'][0]['task_id'],
                **serial_identity(self.namespace, execution["preflight"])}

    def progress(self, result):
        return {'evaluated_cases': result.get('completed_cases', 0), 'metrics': result.get('metrics', {}),
                'task_success': result.get('task_success', {}), 'execution_errors': result.get('execution_errors', 0)}

    def aggregate(self, value):
        if value['protocol_id'] != DEFAULT_PROTOCOL:
            return value
        value.update(default_score_complete=False, metrics={})
        if value['classification'] == 'complete' and value['results_complete']:
            scores = value['streams'][0]['task_success']
            groups = {}
            for config in get_protocol(DEFAULT_PROTOCOL)['configurations']:
                groups.setdefault(config['groups']['task_group'], []).append(scores[config['task_id']])
            value['metrics'] = {name: sum(rates) / len(rates) for name, rates in groups.items()}
            value['metrics']['success'] = value['streams'][0]['metrics']['success']
            value['default_score_complete'] = True
        return value

    def video_artifact(self, case, camera):
        return case.get('video') if camera == 'agentview_left' else None

    def execute_native(self, run, value, stream, output, **supervision):
        frozen = value['preflight']; binding = frozen['binding']
        expected = frozen['native'][str(stream['eval_seed'])]
        if frozen.get('asset_scope') == 'pinned_manifest':
            # The evaluator must return a byte-verified identity for this exact manifest.
            expected = {**expected, 'assets': {**expected['assets'], 'assets_verified': True}}
        spec = {'project': str(self.project), 'cwd': str(output), 'model_binding': binding,
                'model_binding_path': binding['binding_path'], 'model_identity': binding['identity_sha256'],
                'native_python': binding['native_python'], 'source': binding['native_source'],
                'ffmpeg': frozen['ffmpeg'], 'native_identity': expected,
                'configuration': {'tasks': stream['tasks'], 'split': stream['split'], 'eval_seed': stream['eval_seed']}}
        if getattr(self, "simulator", None):
            self.simulator.rpc.call("start")
            spec["paired_policy"] = True
        return execute(spec, **run['_robocasa_serial_budget'], **supervision)

    def assert_stopped(self, run_id):
        super().assert_stopped(run_id)
        _, value, stream = self._run(run_id)
        reap_policy(self.manager.directory / 'runs' / run_id / 'native',
                    {'run_id': run_id, 'execution_id': value['id'], 'stream_id': stream['stream_id']})
