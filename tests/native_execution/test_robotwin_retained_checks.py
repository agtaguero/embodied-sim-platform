import importlib.util
from pathlib import Path
import numpy as np
import pytest

spec = importlib.util.spec_from_file_location('retained', Path(__file__).parents[2] / 'scripts/validation/verify_robotwin_retained.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def sample():
    mask = np.ones((2, 15), dtype=bool)
    mask[-1, 4:] = False
    arrays = {'command__valid_substeps': mask}
    for key in ('joint_drive_position', 'joint_drive_velocity', 'feedforward_force'):
        arrays['command__' + key] = np.where(mask[:, :, None], np.float32(2), np.float32(0)).repeat(3, axis=2)
    metadata = {'T': 2, 'profile': {'joint_order': ['a', 'b', 'c']},
                'quality': {'physics_steps': 19},
                'arrays': {k: {'shape': list(v.shape), 'dtype': str(v.dtype)} for k, v in arrays.items()}}
    return metadata, arrays


def test_partial_final_window_preserves_applied_commands():
    metadata, arrays = sample()
    assert module.check_dense_padding(metadata, arrays)['zero_padding_values'] == 99


@pytest.mark.parametrize('failure', ['padding', 'hole', 'empty', 'intermediate_partial', 'count', 'nan', 'dtype'])
def test_invalid_dense_control_cannot_pass(failure):
    metadata, arrays = sample()
    a = arrays['command__joint_drive_position']
    if failure == 'padding': a[-1, 5, 0] = 1
    elif failure == 'hole': arrays['command__valid_substeps'][-1, 2:4] = [False, True]
    elif failure == 'empty': arrays['command__valid_substeps'][-1] = False
    elif failure == 'intermediate_partial': arrays['command__valid_substeps'][0, -1] = False
    elif failure == 'count': metadata['quality']['physics_steps'] = 20
    elif failure == 'nan': a[0, 0, 0] = np.nan
    elif failure == 'dtype': arrays['command__joint_drive_position'] = a.astype(np.float64)
    with pytest.raises(ValueError): module.check_dense_padding(metadata, arrays)


@pytest.mark.parametrize('terminated,truncated,valid', [
    ([False, True], [False, False], True),
    ([False, False], [False, False], False),
    ([True, True], [False, False], False),
    ([False, True], [False, True], False),
])
def test_native_completion_is_not_only_schema_valid(terminated, truncated, valid):
    arrays = {'terminated': np.array(terminated), 'truncated': np.array(truncated)}
    if valid:
        assert module.check_completion_flags({'T': 2}, arrays)['status'] == 'passed'
    else:
        with pytest.raises(ValueError): module.check_completion_flags({'T': 2}, arrays)
