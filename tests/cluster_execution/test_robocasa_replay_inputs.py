from hashlib import sha256
from types import SimpleNamespace

from packaging.requirements import Requirement
import pytest

from scripts.dev import check_robocasa_replay_inputs as replay


def read(path):
    return (replay.build.ROOT / path).read_bytes()


def test_replay_inventory_is_independent_of_evaluation_and_does_not_add_a_release():
    versions, pins, checksum = replay.inventory(read)
    _, _, evaluation, other, *_ = replay.wheels.candidates(replay.evaluation.ROLE, read)
    shared = versions.keys() & evaluation.keys()
    assert checksum == sha256(read(replay.build.REPLAY_WHEELS)).hexdigest()
    assert len(versions) == len(set(pins.values())) == 86
    assert len(shared) == 57
    assert {name for name in shared if evaluation[name] != versions[name]} == {
        "filelock", "fsspec", "markupsafe", "networkx"
    }
    assert {name for name in shared if versions[name] == evaluation[name] and pins[name] != other[name]} == set()
    assert versions["lerobot"] == "0.4.4" and "lerobot" not in evaluation
    assert "websockets" in evaluation and "websockets" not in versions
    assert replay.ROLE not in replay.wheels.INVENTORIES
    assert replay.ROLE.encode() not in read(replay.updates.WORKSTATION)


@pytest.mark.parametrize("fault", ["base", "supplement", "wheel", "editable", "duplicate"])
def test_replay_rejects_inconsistent_locks_and_wheel_shadowing(fault):
    def change(path):
        raw = read(path)
        if fault == "base" and path.endswith("/requirements.txt"):
            return raw.replace(b"numpy==2.2.5", b"numpy==2.2.4")
        if fault == "supplement" and path.endswith("/replay-imports.lock"):
            return raw.replace(b"lerobot==0.4.4", b"lerobot==0.3.3")
        if path == replay.build.REPLAY_WHEELS:
            if fault == "wheel":
                return raw.replace(b"torch==2.7.1+cpu", b"torch==2.7.1")
            if fault == "editable":
                return raw + b"\nrobocasa==1.0.1 --hash=sha256:" + b"a" * 64 + b"\n"
            if fault == "duplicate":
                return raw + b"\n" + raw.splitlines()[-1]
        return raw

    with pytest.raises(ValueError):
        replay.inventory(change)


@pytest.mark.parametrize("reserve", [0, -1])
def test_missing_original_source_pack_and_invalid_reserve_stop_before_wheels(tmp_path, reserve):
    store = SimpleNamespace(scratch=tmp_path, packs={})
    with pytest.raises(ValueError, match="nonnegative" if reserve < 0 else "Missing registered source pack"):
        replay.review(store, read, reserve)
    assert not list(tmp_path.rglob("*.whl"))


def test_replay_keeps_unavailable_extras_and_legacy_declarations_visible(monkeypatch):
    projects = {"robocasa": {"version": "1.0.1"}, "robosuite": {"version": "1.5.2"}}
    requirements = {
        "robocasa": {"lerobot": Requirement("lerobot==0.3.3"), "tianshou": Requirement("tianshou==0.4.10")},
        "robosuite": {"qpsolvers": Requirement("qpsolvers[quadprog]>=4.3.1")},
    }
    monkeypatch.setattr(replay, "replay_sources", lambda *_: (projects, requirements))
    result = replay.review(SimpleNamespace(wheels={}, checksum="a" * 64), read, 0)
    assert not result["built"] and not result["assets_checked"] and not result["runtime_verified"]
    assert len(result["missing_sha256"]) == 86 and not result["present"]
    assert result["unverified_extras"] == {"qpsolvers": ["quadprog"]}
    assert result["editable_conflicts"] == [
        ["robocasa", "lerobot", "==0.3.3", "0.4.4"], ["robocasa", "tianshou", "==0.4.10", None]
    ]


def test_checkout_rejects_asset_trees_inside_code(tmp_path, monkeypatch):
    from local_platform.generation.robocasa_shared import replay as native

    def stage(inputs, role, reader, store, scratch, reserve):
        name = inputs[0]["destination"]
        (scratch / "sources" / name / "robocasa/models/assets").mkdir(parents=True)
        return [{"destination": name, "commit": "a" * 40}], {}

    monkeypatch.setattr(replay.sources, "registered_checkouts", stage)
    monkeypatch.setattr(native, "runtime_identity", lambda _: {
        "robocasa": {"revision": "a" * 40, "tracked_source_clean": True},
    })
    with pytest.raises(ValueError, match="separately mounted assets"):
        replay.replay_sources(SimpleNamespace(scratch=tmp_path), read, 0)
