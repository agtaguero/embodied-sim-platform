"""Dependency-light policy wire helpers: numpy/protobuf only, no model or engine."""
from . import policy_pb2 as p
from .tensors import encode as tensor_encode, decode

def encode(name,array):
    return p.Tensor.FromString(tensor_encode(name,array).SerializeToString())

def binding_message(s):
    b=s.binding
    return p.Binding(model_id=b.model_id,model_manifest_sha256=b.model_manifest_sha256,
        policy_runtime_release_id=b.runtime.release_id,policy_adapter_release_id=b.adapter.release_id,
        io_profile_id=s.io.release_id,execution_profile_id=b.execution_profile.release_id)

def scope_message(s):
    return p.Scope(project_id=s.project_id,run_id=s.run_id,attempt_id=s.attempt_id,
        shard_id=s.shard_id,policy_epoch=s.binding.policy_epoch)


def fingerprint(request):
    """Stable Act identity; tracing id is deliberately excluded."""
    import hashlib
    q = p.ActRequest()
    q.CopyFrom(request)
    q.header.request_id = ''
    ordered = sorted(q.observations, key=lambda item: item.name)
    del q.observations[:]
    q.observations.extend(ordered)
    return hashlib.sha256(q.SerializeToString(deterministic=True)).hexdigest()
