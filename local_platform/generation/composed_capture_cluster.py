"""Stage one immutable composed instance for the existing interactive Pod session."""
from pathlib import Path

from local_platform.cluster_execution.artifacts import canonical
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner, stage_tree
from .cluster_capture import CaptureAllocation, CaptureTransport

ROUTE = "capture.composed_initial_state"
SCHEMA = "composed-initial-state-session.v1"


def begin(cluster, capture_id, payload, package):
    profile = cluster.profile_for("capture", route=ROUTE)
    document = {
        "schema": SCHEMA,
        "cluster": {"image_digest": profile.image, "profile_sha256": profile.sha256},
        "payload": payload,
    }
    inputs = stage_tree(package, "assets")
    inputs["instance.json"] = canonical(document)
    invocation = {"composed_instance": {"$input": "instance.json"}, "asset_package": {"$input": "assets"}}
    handle = RemoteWorkerRunner(cluster).begin("capture", capture_id, "capture", invocation,
                                               inputs=inputs, route=ROUTE, profile=profile)
    return CaptureTransport(handle), CaptureAllocation(handle, "gpu")

class SubmissionReceipt:
    """Reclaim by the durable run ID when submit's response was interrupted."""

    def __init__(self, cluster, capture_id, attempt_id=None):
        self.cluster = cluster
        self.capture_id = capture_id
        self.attempt_id = attempt_id

    def release(self, outcome):
        if self.cluster is None:
            raise RuntimeError('恢复组合采集需要原集群的提交回执')
        attempt = self.cluster.executor.store.latest_for_run('capture', self.capture_id)
        if self.attempt_id and (attempt is None or attempt['attempt_id'] != self.attempt_id):
            raise RuntimeError('保存的采集回执与当前集群记录不一致')
        if attempt is None:
            # Submission never reached the ledger. No Kubernetes request can
            # precede receipt creation in ClusterExecutor.submit.
            return
        envelope = attempt['envelope']
        expected = {'composed_instance': {'$input': 'instance.json'}, 'asset_package': {'$input': 'assets'}}
        if envelope['handler'] != 'capture' or envelope['payload'].get('invocation') != expected:
            raise RuntimeError('组合实例采集提交回执属于不同的执行入口')
        runner = RemoteWorkerRunner(self.cluster)
        directory = Path(runner.configuration.controller_input_root) / envelope['payload']['input_subdirectory']
        handle = RemoteHandle(runner, attempt, directory)
        CaptureAllocation(handle, 'gpu').release(outcome)
