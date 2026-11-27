"""Malformed, locally readable provenance must be an input error, never a 404/500."""
import json
from zipfile import ZipFile

from fastapi import HTTPException
import pytest

from local_platform.cluster_execution.api import invoke
from local_platform.training.archive import inventory
from tests.models.test_training_contracts import archive


def rewrite(path, member, change):
    with ZipFile(path) as zipped:
        files = {name: zipped.read(name) for name in zipped.namelist()}
    document = json.loads(files[member])
    changed = change(document)
    files[member] = json.dumps(document if changed is None else changed).encode()
    with ZipFile(path, "w") as zipped:
        for name, body in files.items():
            zipped.writestr(name, body)


@pytest.mark.parametrize("member,change,message", [
    ("provenance/export.json", lambda _: [], "来源"),
    ("meta/info.json", lambda _: [], "来源"),
    ("provenance/export.json", lambda r: r.update(episode_provenance={}), "TRAIN"),
    ("provenance/export.json", lambda r: r.update(episode_provenance=[None]), "TRAIN"),
    ("provenance/export.json", lambda r: r["episode_provenance"][0].update(metadata=None), "TRAIN"),
    ("provenance/export.json", lambda r: r["episode_provenance"][0]["metadata"].pop("profile") and None, "机器人"),
    ("provenance/export.json", lambda r: r["episode_provenance"][0]["metadata"].update(profile=[]), "机器人"),
    ("provenance/export.json", lambda r: r["episode_provenance"][0]["metadata"]["profile"].update(command_fields=[]), "机器人"),
    ("provenance/export.json", lambda r: r.pop("features") and None, "字段"),
    ("provenance/export.json", lambda r: r.update(features=[]), "字段"),
    ("provenance/export.json", lambda r: r["features"].update(action=None), "字段"),
    ("provenance/export.json", lambda r: r["features"]["action"].update(dtype=None), "字段"),
    ("provenance/export.json", lambda r: r["features"]["action"].update(shape=2), "字段"),
    ("provenance/export.json", lambda r: r.update(frames="2"), "训练帧"),
    ("provenance/export.json", lambda r: r.update(frames=True), "训练帧"),
    ("provenance/export.json", lambda r: r.update(episodes=True), "TRAIN"),
    ("provenance/export.json", lambda r: r.pop("mapping") and None, "映射"),
    ("provenance/export.json", lambda r: r["mapping"].pop("action") and None, "映射"),
    ("provenance/export.json", lambda r: r["mapping"].update(action=None), "映射"),
    ("provenance/export.json", lambda r: r.pop("dataset_sha256") and None, "版本"),
])
def test_malformed_readable_archive_is_a_descriptive_422(tmp_path, member, change, message):
    path = archive(tmp_path)
    rewrite(path, member, change)
    with pytest.raises(ValueError, match=message):
        inventory(path)
    with pytest.raises(HTTPException) as error:
        invoke(inventory, path)
    assert error.value.status_code == 422
    assert message in error.value.detail
