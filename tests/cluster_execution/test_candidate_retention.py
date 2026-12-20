"""A staged project build owns its receipt until the retention cycle has finished."""

from argparse import Namespace
from unittest.mock import Mock

import pytest

from scripts.dev import image_promotion as flow, release_host, release_inventory as inv


SHA = "sha256:" + "d" * 64
LOCAL = {"role": "web", "schema": "sim-platform-local-image.v1", "local_id": "sha256:" + "a" * 64,
         "local_tag": "sim-platform-build/web:build-20261201-g111111111111-123456789abc"}
FIRST = dict(LOCAL, schema="sim-platform-image-receipt.v1", manifest_digest=SHA)
OTHER = dict(FIRST, local_tag=FIRST["local_tag"][:-12] + "2" * 12)


@pytest.fixture
def site(tmp_path, monkeypatch):
    candidate = tmp_path / "candidates"
    location = {"candidateDirectory": str(candidate), "stateDirectory": str(tmp_path / "state"),
                "formal": {"url": "https://formal.invalid", "pull": "formal.invalid"},
                "candidate": {"url": "https://candidate.invalid", "pull": "candidate.invalid"}}
    inv.write(tmp_path / "site.json", location)
    entry = candidate / "web" / (SHA[7:] + ".json")
    entry.parent.mkdir(parents=True)
    inv.write(entry, {"staged": 1, "receipt": FIRST, "plannedRevision": "r5"})
    inv.write(tmp_path / "receipt", FIRST)
    inv.write(tmp_path / "other", OTHER)
    inv.write(tmp_path / "local", LOCAL)
    monkeypatch.setattr(flow, "client", lambda *_: pytest.fail("reached registry"))
    return Namespace(path=tmp_path / "site.json", site=location, entry=entry)


@pytest.mark.parametrize("command", ["promote", "rollback", "sweep", "discard"])
def test_invalid_completion_cannot_start_an_operation(tmp_path, site, monkeypatch, command):
    monkeypatch.setattr(flow, "operate", lambda *a, **kw: pytest.fail("reached site operation"))
    args = Namespace(command=command, site=site.path, completed_build=[tmp_path / "local"])
    with pytest.raises(ValueError, match="local configuration ID"):
        flow.run(args, {"web": {}})


@pytest.mark.parametrize("command", ["promote", "rollback", "sweep", "discard"])
@pytest.mark.parametrize("recorded", [False, True])
def test_same_digest_cannot_abandon_another_build(tmp_path, site, monkeypatch, command, recorded):
    monkeypatch.setattr(flow, "check_receipt", lambda *_: ("web", SHA, "recipe"))
    monkeypatch.setattr(flow, "operate", lambda *a, **kw: pytest.fail("reached site operation"))
    before = site.entry.read_bytes()
    files = [tmp_path / "other"]
    if not recorded:
        site.entry.rename(tmp_path / "saved")
        files.insert(0, tmp_path / "receipt")
    args = Namespace(command=command, site=site.path, completed_build=files)
    with pytest.raises(ValueError, match="different.*receipt"):
        flow.run(args, {"web": {}})
    if recorded:
        assert site.entry.read_bytes() == before


@pytest.mark.parametrize("retiring", [False, True])
@pytest.mark.parametrize("receipt", [OTHER, dict(FIRST, material_catalog={"sha256": "0" * 64})])
def test_conflict_stops_before_upload_and_does_not_move_the_schedule(tmp_path, site, monkeypatch, retiring, receipt):
    if retiring:
        inv.write(site.entry, dict(inv.read(site.entry), retireLocal=True))
    before = site.entry.read_bytes()
    inv.write(tmp_path / "other", receipt)
    inv.write(tmp_path / "plan", {"revision": "r6", "images": {"web": SHA}})
    args = Namespace(receipt=tmp_path / "other", for_plan=tmp_path / "plan")
    monkeypatch.setattr(flow, "stage", lambda *a, **kw: pytest.fail("reached upload"))
    with pytest.raises(ValueError, match="different.*receipt"):
        flow.stage_record(site.site, args, {"web": {}})
    assert site.entry.read_bytes() == before


def test_restaging_exact_project_receipt_retains_original_time_and_can_reschedule(tmp_path, site, monkeypatch):
    inv.write(tmp_path / "plan", {"revision": "r6", "images": {"web": SHA}})
    args = Namespace(receipt=tmp_path / "receipt", for_plan=tmp_path / "plan")
    monkeypatch.setattr(flow, "stage", Mock(return_value=SHA))
    flow.stage_record(site.site, args, {"web": {}})
    assert inv.read(site.entry) == {"staged": 1, "receipt": FIRST, "plannedRevision": "r6"}


def test_rollback_sweeps_only_the_prechecked_snapshot(tmp_path, site, monkeypatch):
    checked = []
    monkeypatch.setattr(flow, "check_receipt", lambda *_: ("web", SHA, "recipe"))

    def operate(args, catalog, location, **kwargs):
        checked.append(args.command)
        if args.command == "rollback":
            inv.write(tmp_path / "receipt", OTHER)
        else:
            assert kwargs["completed"] == [FIRST]

    monkeypatch.setattr(flow, "operate", operate)
    args = Namespace(command="rollback", site=site.path, completed_build=[tmp_path / "receipt"])
    flow.run(args, {"web": {}})
    assert checked == ["rollback", "sweep"]


def test_local_only_receipt_cannot_authorize_cleanup(monkeypatch):
    monkeypatch.setattr(release_host, "docker", lambda *_: pytest.fail("reached Docker"))
    monkeypatch.setattr(inv, "publish_versions", lambda *_: pytest.fail("reached publication"))
    with pytest.raises(ValueError, match="local configuration ID"):
        release_host.sync_host({}, "local", [LOCAL], set(), True, {}, inv.RELEASE_TAG, None)
    with pytest.raises(ValueError, match="local configuration ID"):
        inv.sync(None, {}, {}, set(), True, receipts=[LOCAL])
