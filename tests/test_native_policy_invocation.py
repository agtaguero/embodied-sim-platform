"""Real owned subprocesses with synthetic work; no simulator or checkpoint."""
import json
from pathlib import Path
import sys

import pytest

from local_platform.native_policy_invocation import execute
from local_platform.native_processes import _live_group


@pytest.mark.parametrize('mode', ['complete', 'cancel', 'log_budget'])
def test_supervisor_fences_output_and_reaps_before_return(tmp_path, mode):
    (tmp_path / 'synthetic_native.py').write_text('''import sys,time
from pathlib import Path
output=Path(sys.argv[sys.argv.index('--output')+1])
(output/'phase.json').write_text('{"phase":"evaluating"}')
mode=__import__('json').loads(Path(sys.argv[sys.argv.index('--request')+1]).read_text())['configuration']['mode']
if mode=='log_budget': print('x'*4096, flush=True)
if mode!='complete': time.sleep(30)
''')
    output = tmp_path / 'output'
    spec = {'cwd': str(output), 'project': str(tmp_path), 'native_python': sys.executable,
            'model_binding': {}, 'model_binding_path': '/fixture/binding', 'model_identity': 'a'*64,
            'configuration': {'mode': mode}, 'source': '/fixture/source', 'native_identity': {}, 'ffmpeg': {}}
    phases, collections = [], []
    def collect(request, *, exit_code):
        assert exit_code == 0
        collections.append(request['request_sha256'])
        return {'status': 'completed', 'cases': [], 'metrics': {}, 'completed_cases': 0, 'execution_errors': 0}
    result = execute(spec, benchmark='synthetic', worker_module='synthetic_native', requested_cases=1,
                     collect=collect, cancelled=lambda: mode=='cancel' and (output/'phase.json').exists(),
                     wall_seconds=10, log_bytes=1024, phase=phases.append, ownership={'run_id': 'fixture'})
    assert result['cleanup_complete'] and phases[-2:] == ['cleaning_up', 'finished']
    registry = json.loads((output/'processes.json').read_text())
    assert registry['context'] == {'run_id': 'fixture'}
    assert all(not _live_group(row) for row in registry['processes'])
    if mode == 'complete':
        assert result['status'] == 'completed' and len(collections) == 1
    else:
        assert not collections
        assert result['status'] == ('cancelled' if mode == 'cancel' else 'failed')
        assert result['execution_errors'] == (0 if mode == 'cancel' else 1)
