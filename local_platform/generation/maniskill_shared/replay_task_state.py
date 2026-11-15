"""Read-only checks for state omitted from native get_state_dict.

Attribute names, shapes, values and tolerances belong to the selected task
profile, so changing one task's parameters cannot invalidate another task.
"""
import numpy as np
from ..native import array


class FixedTaskState:
    def __init__(self, contract, label):
        self.contract, self.label = contract, label

    def task_snapshot(self, native):
        """Read native task state without recreating its rendering algorithm."""
        contract = self.contract
        values = {name: array(getattr(native, name))
                  for name in (*contract['array_shapes'], *contract['constants'])}
        if any(values[name].shape != tuple(shape) for name, shape in contract['array_shapes'].items()):
            raise ValueError(f'{self.label} native fixed task array shapes differ')
        if any(values[name].shape != () or abs(float(values[name]) - expected) > contract['constant_tolerance']
               for name, expected in contract['constants'].items()):
            raise ValueError(f'{self.label} native task constants differ')
        for name, expected in contract['fixed_values'].items():
            if not np.allclose(values[name], expected, rtol=0, atol=contract['fixed_value_tolerance']):
                raise ValueError(f'{self.label} native fixed goal constants differ')
        return values

    def check_fixed_goals(self, reset_state, source_state):
        # Historical GPU offsets introduce rounding; never snap actors or masks.
        errors = {key: float(np.max(np.abs(reset_state['actors/' + key] - source_state['actors/' + key])))
                  for key in self.contract['goal_actors']}
        if any(error > self.contract['goal_tolerance'] for error in errors.values()):
            raise ValueError(f'{self.label} source fixed goal disagrees with native reset: ' + str(errors))
        return errors

    def before_restore(self, native, reset_state, source_state):
        return self.task_snapshot(native), self.check_fixed_goals(reset_state, source_state)

    def after_restore(self, native, before):
        snapshot, errors = before
        restored = self.task_snapshot(native)
        if any(not np.array_equal(restored[key], value) for key, value in snapshot.items()):
            raise ValueError(f'{self.label} native unsaved task attributes changed during initial state restore')
        return {'fixed_goal_reset_max_abs_error': errors, 'unsaved_task_attributes_unchanged': True}


class ResetRewardState:
    def __init__(self, contract, label):
        self.contract, self.label = contract, label

    def check_reset_reward_history(self, native):
        # Official reset owns this reward-only marker; scene restoration excludes it.
        history = array(getattr(native, self.contract['attribute']))
        if (history.shape != tuple(self.contract['shape']) or history.dtype != np.dtype(self.contract['dtype'])
                or np.any(history != self.contract['value'])):
            raise ValueError(f'{self.label} native reset reward history must be singleton float32 zero')

    def before_restore(self, native, reset_state, source_state):
        self.check_reset_reward_history(native)

    def after_restore(self, native, before):
        self.check_reset_reward_history(native)
        return {}
