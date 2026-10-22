"""Shared admission for single-backend portable workloads; no simulator imports."""
from __future__ import annotations
from .models import Mode

class BindingError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code

def require(ok, code, detail):
    if not ok:
        raise BindingError(code, detail)

def validate_binding(task, runtime, profile, io, binding, mode, recipe=None, preset=None):
    """Validate an already resolved immutable graph, not only a backend name."""
    require((profile.task_release_id, profile.runtime_bundle_release_id, profile.io_profile_id) ==
            (task.release_id, runtime.release_id, io.release_id), 'BINDING_MISMATCH', 'task/runtime/IO graph mismatch')
    require(mode in runtime.supported_modes and mode in profile.supported_modes,
            'MODE_UNSUPPORTED', 'mode is not supported by runtime and profile')
    if task.task_kind == 'NATIVE_TASK':
        require(binding is None and profile.task_backend_binding_id is None,
                'BINDING_MISMATCH', 'native task cannot receive portable binding')
        require(runtime.execution_kind == 'NATIVE_WRAPPER',
                'BINDING_MISMATCH', 'native task must use native wrapper')
    else:
        d = task.portable_definition
        require(binding is not None and profile.task_backend_binding_id == binding.release_id,
                'BINDING_MISMATCH', 'portable task requires the registered backend binding')
        require(runtime.execution_kind == 'MANAGED_TASK' and runtime.step_owner == 'PLATFORM_BACKEND',
                'BINDING_MISMATCH', 'portable runtime must have exactly one platform backend step owner')
        require((binding.task_release_id, binding.runtime_bundle_release_id, binding.io_profile_id,
                 binding.robot_profile_id, binding.controller_profile_id, binding.backend) ==
                (task.release_id, runtime.release_id, io.release_id, profile.robot_profile_id,
                 profile.controller_profile_id, runtime.backend),
                'BINDING_MISMATCH', 'backend binding references do not match selected profile')
        require(mode in binding.validated_modes, 'MODE_NOT_VALIDATED', 'selected binding has no evidence for this mode')
        require(binding.reset_capability == profile.reset_capability, 'BINDING_MISMATCH', 'reset capability mismatch')
        require(binding.semantic_state_schema_id == d.semantic_state_schema_id,
                'SEMANTIC_STATE_MISMATCH', 'state convention/schema differs from shared task')
        require(set(d.required_state_fields) <= set(binding.available_state_fields),
                'SEMANTIC_STATE_MISSING', 'required semantic state is unavailable')
        require(set(d.entity_roles) == set(binding.mapping.entity_paths),
                'BINDING_MISMATCH', 'every declared entity role must map exactly once')
        require(set(d.joint_roles) == set(binding.mapping.joints),
                'BINDING_MISMATCH', 'every declared joint role must map exactly once')
    if mode == Mode.GENERATION:
        require(recipe is not None and recipe.task_release_id == task.release_id and
                profile.release_id in recipe.compatibility_profile_ids,
                'INCOMPATIBLE_PROFILE', 'recipe is not authorized for the task/profile')
        require(recipe.generator_id in runtime.generator_ids,
                'GENERATOR_UNAVAILABLE', 'generator is not installed in the selected runtime')
        from .generator_packages import select_generator,GeneratorPackageError
        try:select_generator(runtime,recipe)
        except GeneratorPackageError as e:raise BindingError(e.code,str(e)) from e
        if binding is not None:
            require(recipe.generator_id in binding.generator_ids,
                    'GENERATOR_UNAVAILABLE', 'generator has not been validated on this binding')
        if recipe.command_mode == 'SEMANTIC_GOAL':
            require(binding is not None and recipe.goal_schema_id == task.portable_definition.goal_schema_id,
                    'GOAL_SCHEMA_MISMATCH', 'semantic goal requires portable task and matching goal schema')
            require(set(recipe.required_semantic_fields) <= set(binding.available_state_fields),
                    'SEMANTIC_STATE_MISSING', 'generator-required state is unavailable')
            require(set(recipe.required_goal_kinds) <= set(binding.goal_kinds),
                    'GOAL_UNSUPPORTED', 'controller cannot execute the required goal kinds')
    if mode == Mode.SESSION:
        require(preset is not None and preset.task_release_id == task.release_id and
                profile.release_id in preset.compatibility_profile_ids,
                'PRESET_NOT_AUTHORIZED', 'training preset is not valid for selected task/profile')
        if binding is not None:
            require(preset.success_evaluator_id == task.portable_definition.success_evaluator_id,
                    'SEMANTIC_STATE_MISMATCH', 'training success criterion differs from portable task')
    return binding

def validate_source_transfer(recipe, source, target_binding):
    """No automatic raw action replay across engines. Existing source qualification still applies."""
    if recipe.method != 'DEMO_AUGMENT' or target_binding is None:
        return
    p = source.execution_provenance
    if recipe.source_transfer_policy == 'SAME_BINDING':
        require(p is not None and p.task_backend_binding_id == target_binding.release_id,
                'SOURCE_BINDING_MISMATCH', 'source requires same binding or a registered retarget recipe')
    else:
        require(recipe.retarget_adapter_id is not None and recipe.release_id in source.augmentation_ready_recipe_ids,
                'RETARGET_NOT_VALIDATED', 'source has not been qualified for this retarget adapter')
