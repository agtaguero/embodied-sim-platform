"""Saved native resource scene shared by policy evaluation tests."""
from copy import deepcopy
import shutil
import pytest

from local_platform.composed_tasks import worker
from local_platform.data_assets.dataset import digest
from local_platform.scene_composition.worker import _ref
from tests.resources.test_composed_task_worker import PANDA, native_request


@pytest.fixture(scope="module")
def saved_source(tmp_path_factory):
    monkeypatch = pytest.MonkeyPatch()
    try:
        request = native_request.__wrapped__(monkeypatch)
        initial = worker.execute(request)
    finally:
        monkeypatch.undo()
    directory = tmp_path_factory.mktemp("resource-evaluation-native")
    root = directory / "inputs"
    package = root / "request-rgin-gen-test" / "files"
    robot = request["composition"]["nodes"][0]["asset"]
    staged = package / robot["resource_id"] / robot["version_id"]
    shutil.copytree(PANDA, staged)
    scene = {"kind": "scene", "resource_id": "scene", "version_id": "v_scene",
             "content_sha256": worker.digest(request["composition"]["scene"]),
             "data": request["composition"]["scene"]}
    task = request["task"]
    instance = {"kind": "instance", "resource_id": "instance", "version_id": "v_instance",
        "content_sha256": "1"*64, "data": {"task": _ref(task), "seed": request["composition"]["seed"],
        "static_configuration": {"native_snapshot": initial["snapshot"], "scene": _ref(scene)}}}
    nodes = deepcopy(request["composition"]["nodes"])
    nodes[0]["entrypoint"] = f"{robot['resource_id']}/{robot['version_id']}/panda.xml"
    entry = {"instance": instance, "task": task, "scene": scene, "nodes": nodes,
             "snapshot": initial["snapshot"], "source_family_id": "family-fixed-native-instance"}
    files = [{**item, "path": f"{robot['resource_id']}/{robot['version_id']}/{item['path']}"}
             for item in robot["data"]["files"]]
    binding = {"instances": [entry], "files": files, "runtime_identity": initial["runtime_identity"]}
    binding["identity_sha256"] = digest(binding)
    return directory, root, package, binding, request, initial
