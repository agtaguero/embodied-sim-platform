"""MOCK metadata only: no executable robotics wheel is provided."""
from embodied_contracts.models import GeneratorInstallation

def mock_installations(ids, semantic=False):
    return [GeneratorInstallation(generator_id=g,generator_release_id=g+'_r1',distribution='mock-generator-'+str(i),
        version='1.0.0',source_commit='0'*40,wheel_filename='mock_generator_'+str(i)+'-1.0.0-py3-none-any.whl',
        wheel_ref=dict(artifact_id='artifact_'+g,sha256=str(i+1)*64,size_bytes=128),
        entry_point_name=g,entry_point_value='embodied_mock.not_a_robot:factory',
        methods=['DEMO_AUGMENT' if 'augment' in g else 'SCRIPT_PLANNER'],
        command_modes=['SEMANTIC_GOAL' if semantic else 'NATIVE_ACTION']) for i,g in enumerate(ids)]

def mock_lock():return dict(artifact_id='artifact_mock_generator_lock',sha256='e'*64,size_bytes=64)
