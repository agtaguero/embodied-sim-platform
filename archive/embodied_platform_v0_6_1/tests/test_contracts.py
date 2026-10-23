from pathlib import Path
from io import BytesIO
import hashlib,json,zipfile
import numpy as np,pytest,yaml,jsonschema
from pydantic import ValidationError
from google.protobuf import descriptor_pb2,descriptor_pool
from embodied_contracts.models import *
from embodied_contracts.dataset import pack_episode,validate_shard
from embodied_contracts.tensors import encode,decode
from embodied_mock.fixtures import seed
from embodied_mock.control import create_app
ROOT=Path(__file__).resolve().parents[1]

def test_schemas_wellformed():
    for file in (ROOT.parents[1]/'contracts/schemas').glob('*.json'):jsonschema.Draft202012Validator.check_schema(json.loads(file.read_text()))

def test_openapi_refs_and_operation_ids():
    doc=yaml.safe_load((ROOT.parents[1]/'contracts/control-plane.openapi.yaml').read_text());ops=[]
    def walk(x):
        if isinstance(x,dict):
            if '$ref' in x:
                assert x['$ref'].startswith('#/');p=doc
                for part in x['$ref'][2:].split('/'):p=p[part]
            if 'operationId' in x:ops.append(x['operationId'])
            for value in x.values():walk(value)
        elif isinstance(x,list):
            for v in x:walk(v)
    walk(doc);assert len(ops)==len(set(ops)) and len(ops)>=30

def test_openapi_matches_generated_source():
    exported=yaml.safe_load((ROOT.parents[1]/'contracts/control-plane.openapi.yaml').read_text())
    assert exported['paths']==create_app().openapi()['paths']

def test_model_schema_against_example():
    schema=json.loads((ROOT.parents[1]/'contracts/schemas/ModelCreate.schema.json').read_text());example=json.loads((ROOT/'examples/model.create.json').read_text());jsonschema.validate(example,schema)

def test_descriptor_roundtrip():
    data=(ROOT.parents[1]/'contracts/simulation.desc').read_bytes();fds=descriptor_pb2.FileDescriptorSet.FromString(data);pool=descriptor_pool.DescriptorPool()
    file=pool.AddSerializedFile(fds.file[0].SerializeToString());assert len(file.services_by_name['SimulationDataPlane'].methods)==4
    assert file.message_types_by_name['ResetTarget'].fields_by_name['case_id'].number==5

@pytest.mark.parametrize('dtype',[np.dtype('uint8'),np.dtype('<f4'),np.dtype('>f4'),np.dtype('<i8'),np.dtype('?')])
def test_tensor_roundtrip(dtype):
    a=np.array([[0,1],[1,0]],dtype=dtype);b=decode(encode('tensor',a));assert np.array_equal(a,b)

def episode_arrays(t=2):
    return {'obs__proprio':np.zeros((t+1,2),dtype=np.float32),'action__command':np.ones((t,1),dtype=np.float32),'rewards':np.array([0]*(t-1)+[1.],dtype=np.float64),'terminated':np.array([False]*(t-1)+[True]),'truncated':np.zeros(t,dtype=bool),'sim_time_ns':np.arange(t+1,dtype=np.int64)*50000000}
def metadata():return dict(episode_id='episode_mock_v1',task_release_id='task_mock_a_v1',io_profile_id='io_mock_v1',source_family_id='family_mock_v1',split='TRAIN')
def test_dataset_roundtrip():
    blob=pack_episode(metadata(),episode_arrays());index=validate_shard(blob);assert index['episodes'][0]['T']==2

def test_dataset_alignment_reject():
    arrays=episode_arrays();arrays['obs__proprio']=np.zeros((2,2),dtype=np.float32)
    with pytest.raises(ValueError,match='T\\+1/T'):pack_episode(metadata(),arrays)

def test_dataset_object_reject():
    a=episode_arrays();a['extra']=np.array([{'x':1}],dtype=object)
    with pytest.raises(ValueError,match='object'):pack_episode(metadata(),a)

def test_zip_slip_reject():
    buffer=BytesIO()
    with zipfile.ZipFile(buffer,'w') as z:z.writestr('../bad.txt','x')
    with pytest.raises(ValueError,match='unsafe'):validate_shard(buffer.getvalue())

def test_terminal_observation_required():
    a=episode_arrays();a['terminated'][0]=True
    with pytest.raises(ValueError,match='completed episode'):pack_episode(metadata(),a)

def test_immutable_binding_validation():
    cat,_,_=seed();runtime=cat['runtime_mock_v1'].model_dump();runtime['step_owner']='PLATFORM_BACKEND'
    with pytest.raises(ValidationError):RuntimeBundleRelease.model_validate(runtime)

def test_required_source_state_validation():
    with pytest.raises(ValidationError):Case(case_id='case_x',repeat_id=0,initialization_kind='UPSTREAM_STATE',environment_seed=0,policy_seed=0)


def test_dataset_visual_only_observation():
    a=episode_arrays();del a['obs__proprio'];a['obs__camera']=np.zeros((3,8,8,3),dtype=np.uint8)
    assert validate_shard(pack_episode(metadata(),a))['episodes'][0]['T']==2

def test_dataset_stage_out_of_range():
    m=metadata();m['stage_ranges']=[dict(stage_id='stage_a',start_step=0,end_step_exclusive=3,reference_entity='object_box')]
    with pytest.raises(ValueError,match='stage'):pack_episode(m,episode_arrays())

def test_dataset_missing_object_array():
    m=metadata();m['object_poses_array_name']='obs__object_poses'
    with pytest.raises(ValueError,match='object poses'):pack_episode(m,episode_arrays())


def test_artifact_validation_report_reject_inconsistent():
    with pytest.raises(ValidationError):ArtifactJobReport(work_id='work_a',project_id='project_a',attempt_id='attempt_a',instance_id='instance_a',lease_generation=1,input_spec_sha256='0'*64,verdict='ACCEPT',checks=[dict(check_id='shape_check',passed=False,detail='wrong shape')])
