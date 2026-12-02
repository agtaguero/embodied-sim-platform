"""Run inside the site orchestrator with the administrator's proposed cluster configuration on stdin."""
import json
import os
from pathlib import Path
import sys

from local_platform.cluster_execution.configuration import ClusterConfiguration
from local_platform.cluster_execution.executor import ClusterExecutor
from local_platform.cluster_execution.models import identifier
from local_platform.cluster_execution.runner import RemoteHandle, RemoteWorkerRunner
from local_platform.cluster_execution.service import ClusterService
from local_platform.models.cluster_qualification import HANDLER, MAX_PROOF_BYTES, SCOPES, _digest, _validate_proof
from local_platform.persistence.postgres import connect, credential_path


def qualify(request):
    config = ClusterConfiguration.from_dict(request["clusterConfiguration"])
    live = ClusterConfiguration.load(Path(os.environ["SIM_PLATFORM_CLUSTER_CONFIG"]))
    if config.artifact_backend != "s3" or (live.namespace, live.callback_url, live.artifact_backend) != (
            config.namespace, config.callback_url, config.artifact_backend):
        raise ValueError("Use the deployed object-backed site's task authority for release qualification")
    model_id = request["model"]
    profile = config.profiles[request["profile"]]
    with connect(credential_path(), options="-c default_transaction_read_only=on") as db:
        row = db.execute("""SELECT m.payload, q.attempt_id FROM sim_models.models m JOIN remote_model_qualifications q
                            ON m.id=q.model_id WHERE m.id=%s""", (model_id,)).fetchone()
    if not row:
        raise ValueError("No enrolled qualification for this registered model")
    model = json.loads(row[0])
    kind = model["cluster_model_kind"]
    if model["status"] != "READY" or kind not in profile.qualification or HANDLER not in profile.handlers:
        raise ValueError("Target profile does not qualify this registered model")
    if kind == "vla" and model["algorithm"] not in profile.qualification[kind]["algorithms"]:
        raise ValueError("Target profile does not own this model algorithm")
    directory = Path(os.environ["SIM_PLATFORM_DATA"])
    executor = ClusterExecutor.from_configuration(directory, config)
    try:
        original = executor.store.get(row[1])["envelope"]["profile_snapshot"]
        if not original.get("model_artifact") or original["model_artifact"] != profile.model_artifact:
            raise ValueError("Qualification must use the same fixed model object and manifest as the registration")
        invocation = {"kind": kind, "model_id": model_id, "name": model["name"]}
        if kind == "vla":
            invocation["algorithm"] = model["algorithm"]
        run_id = identifier("release-" + model_id + "-" + profile.sha256[:16] + "-" + request["trial"], "release qualification")
        runner = RemoteWorkerRunner(ClusterService(executor))
        scope = SCOPES[kind]
        attempt = executor.store.latest_for_run(scope, run_id)
        if attempt is None:
            if request["action"] != "submit":
                raise ValueError("Submit this qualification before collecting its result")
            attempt = runner.begin(scope, run_id, HANDLER, invocation, profile=profile).attempt
        envelope = attempt["envelope"]
        if (envelope["handler"] != HANDLER or (envelope["profile_sha256"], envelope["image_digest"]) != (profile.sha256, profile.image)
                or any(envelope["payload"]["invocation"].get(k) != v for k, v in invocation.items())):
            raise ValueError("Recovered qualification differs from its fixed model and execution profile")
        if request["action"] == "submit" or not attempt["cleanup_complete"]:
            return dict(attempt_id=attempt["attempt_id"], state=attempt["state"], cleanup_complete=attempt["cleanup_complete"])
        if request["action"] != "finish" or attempt["state"] != "succeeded":
            raise ValueError(f"Qualification did not succeed: {attempt['state']} {attempt.get('last_error')}")
        handle = RemoteHandle(runner, attempt)
        with runner.verify(handle, attempt) as verified:
            proof = verified.json("cluster-qualification.json", max_bytes=MAX_PROOF_BYTES)
            _validate_proof(proof, profile.sha256, profile.image, model_id)
            if (verified.result.get("qualification") != proof or proof["kind"] != kind or
                    proof["model"].get("weights_sha256") != model.get("weights_sha256")):
                raise ValueError("Sealed release qualification and registered model weights differ")
            attempt_id = verified.attempt["attempt_id"]
            folder = directory / "models" / model_id / "qualifications" / attempt_id
            if proof["manifest"] is not None:
                verified.copy_file("qualification/models/" + model_id + "/manifest.json", folder / "manifest.json")
            elif kind != "vla" and proof["model"].get("manifest_sha256"):
                source = f"qualification/models/{model_id}/{kind}-request.json"
                if _digest(verified.json(source, max_bytes=1024**2)) != proof["model"]["manifest_sha256"]:
                    raise ValueError("Native release request differs from its sealed manifest")
                verified.copy_file(source, folder / "manifest.json")
            verified.copy_file("cluster-qualification.json", folder / "cluster-qualification.json")
            return dict(profile_id=profile.id, attempt_id=attempt_id, qualification_sha256=proof["qualification_sha256"])
    finally:
        executor.close()


if __name__ == "__main__":
    print(json.dumps(qualify(json.load(sys.stdin))))
