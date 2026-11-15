"""Exact task registration for dynamic-door MimicGen generation."""
from ..robocasa_mimicgen_tasks_source import load_task_definition
from ..provider_registry import registration
from ..robocasa_mimicgen_tasks_runtime import bind_execution, verify_bound_execution

TASK_PROVIDERS = {
    'OpenCabinet': 'robocasa_mimicgen_open_cabinet',
    'OpenFridge': 'robocasa_mimicgen_open_fridge',
}


def task_binding(task_id):
    """Only a reviewed local task file with its own registration is executable."""
    if not isinstance(task_id, str) or task_id not in TASK_PROVIDERS:
        raise ValueError('Dynamic-door binding requires exact OpenCabinet or OpenFridge')
    definition = load_task_definition(task_id)
    task = definition.get('runtime', {})
    provider = registration(task.get('provider_id'))
    path = f'config/generation/robocasa-mimicgen-tasks/{task_id}.json'
    selected = [name for name in provider['sources']
                if name.startswith('config/generation/robocasa-mimicgen-tasks/')
                and '/assets/' not in name]
    if (definition.get('schema_version') != 'robocasa-mimicgen-task.v1'
            or definition.get('task_id') != task_id
            or definition.get('official_task_name') != task_id
            or provider['module'] != 'robocasa_mimicgen_open_multi_door' or selected != [path]
            or task.get('provider_id') != TASK_PROVIDERS[task_id]
            or len(task.get('official_subtasks', [])) != 4
            or task.get('recipe_id') != f'robocasa.{task_id}.mimicgen.v1'):
        raise ValueError('Unsupported official MimicGen task registration binding')
    return definition, task


def recipe_binding(task_id):
    _, task = task_binding(task_id)
    return dict(id=task['recipe_id'], provider=task['provider_id'], task_id=task_id,
        benchmark_id='robocasa', robot_id='PandaOmron', method='DEMO_AUGMENT',
        source_kind='official', backend_id='mujoco', control_mode='HYBRID_MOBILE_BASE_OSC_POSE')


def execution_binding(runtime_root, task_id, *, fresh=False):
    return bind_execution(runtime_root, task_id, task_binding, fresh=fresh)


def verify_execution(spec):
    return verify_bound_execution(spec, recipe_binding, execution_binding)
