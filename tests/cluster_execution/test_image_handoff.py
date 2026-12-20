"""A new main commit or site revision invalidates a local update before work starts."""

from hashlib import sha256
import json
from pathlib import Path
import shutil

import pytest

from scripts.dev import build_capability_image as build, check_offline_build as offline, image_handoff as handoff
from . import test_check_offline_build as materials


batch = materials.batch
DATA = "local_platform/data_assets/worker.py"
CHART = "config/kubernetes/chart/values.yaml"
EXAMPLE = "config/kubernetes/cluster.example.json"


@pytest.fixture
def site(batch, monkeypatch):
    if build.git(batch.repo, "branch", "--show-current") != "main":
        build.git(batch.repo, "branch", "-m", "main")
    batch.base = build.git(batch.repo, "rev-parse", "HEAD")
    batch.path_state = Path(materials.release(batch, batch.base))
    batch.bases = {"PYTHON_IMAGE": batch.image.ref}
    for module, method in ((offline, "_docker"), (offline.offline_staging, "batch")):
        monkeypatch.setattr(module, method, lambda *a, **kw: pytest.fail("this entry must stay read-only"))
    return batch


def plan(site, head, **kw):
    return handoff.review(site.repo, head, site.path_state, site.order, site.pin, site.bases, **kw)


@pytest.mark.parametrize("paths,decision", [
    (["docs/change.md"], "noop"), ([DATA], "build"), ([CHART], "deployment-review"),
    ([EXAMPLE], "noop"), ([EXAMPLE, DATA], "build"), ([EXAMPLE, CHART], "deployment-review"),
    ([CHART, DATA], "deployment-review"),
])
def test_change_and_deployment_decisions_are_separate_and_repeatable(site, paths, decision):
    original = site.path_state.read_bytes()
    for path in paths:
        head = materials.change(site.repo, path)
    first = plan(site, head)
    receipt = site.path_state.with_name("handoff.json")
    receipt.write_text(json.dumps(first))
    assert plan(site, head, verify=receipt) == first
    assert first["decision"] == decision
    assert first["rebuild"] == (["worker-data"] if DATA in paths else [])
    assert first["deployment_paths"] == ([CHART] if CHART in paths else [])
    assert first["state_sha256"] == sha256(original).hexdigest()
    assert first["source_commit"] == head and first["release_revision"] == "r2"
    assert first["catalog_sha256"] == sha256(site.catalog.read_bytes()).hexdigest()
    assert all(first[key] is False for key in ("built", "deployed", "package_payloads_checked"))
    assert site.path_state.read_bytes() == original and str(site.repo.parent) not in json.dumps(first)
    assert not site.path_state.with_name("pending.json").exists()


def test_topic_checkout_untracked_and_staged_inputs_never_replace_main(site):
    original = plan(site, site.base)
    build.git(site.repo, "checkout", "-qb", "topic")
    other = materials.change(site.repo, DATA)
    (site.repo / DATA).write_bytes(b"not committed")
    build.git(site.repo, "add", "--", DATA)
    (site.repo / "extra").write_text("untracked")
    assert plan(site, site.base) == original
    for ref in (other, "HEAD", site.base[:12], "main"):
        with pytest.raises(ValueError, match="main"):
            plan(site, ref)
    build.git(site.repo, "branch", "-d", "main")
    with pytest.raises(ValueError, match="main"):
        plan(site, site.base)


@pytest.mark.parametrize("change", ["head", "ledger", "event", "site", "pending", "source", "bool", "rebuild"])
def test_handoff_cannot_be_replayed_with_a_different_authority_or_altered_result(site, change):
    head = materials.change(site.repo, DATA)
    job = plan(site, head)
    receipt = site.path_state.with_name("old.json")
    if change == "head":
        head = materials.change(site.repo, CHART)
        assert plan(site, head)["decision"] == "deployment-review"
    elif change == "ledger":
        site.path_state.write_bytes(site.path_state.read_bytes() + b"\n")
    elif change == "site":
        other = site.repo.parent / "second" / "releases.json"
        other.parent.mkdir()
        shutil.copyfile(site.path_state, other)
        site.path_state = other
    elif change == "pending":
        site.path_state.with_name("pending.json").symlink_to("missing.json")
    elif change == "source":
        job["source_commit"] = site.base
    elif change == "bool":
        job["deployed"] = 0
    elif change == "rebuild":
        job["rebuild"] = []
    else:
        job["event_id"] = "0" * 64
    receipt.write_text(json.dumps(job))
    with pytest.raises(ValueError, match="stale|pending"):
        plan(site, head, verify=receipt)


@pytest.mark.parametrize("change", ["pending", "main", "ledger"])
def test_finish_rechecks_inputs_even_when_the_plan_is_a_noop(site, monkeypatch, change):
    previous = offline.check

    def race(*args, **kwargs):
        output = previous(*args, **kwargs)
        if change == "main":
            materials.change(site.repo, DATA)
        elif change == "ledger":
            site.path_state.write_bytes(site.path_state.read_bytes() + b"\n")
        else:
            site.path_state.with_name("pending.json").write_text("{}")
        return output

    monkeypatch.setattr(offline, "check", race)
    with pytest.raises(ValueError, match="main|ledger|pending"):
        plan(site, site.base)


@pytest.mark.parametrize("change", ["linked", "renamed", "duplicate", "journal", "parent"])
def test_only_one_ordinary_accepted_state_can_be_used(site, change):
    if change == "linked":
        real = site.path_state.rename(site.path_state.with_name("old.json"))
        site.path_state.symlink_to(real)
    elif change == "renamed":
        site.path_state = site.path_state.rename(site.path_state.with_name("working.json"))
    elif change == "duplicate":
        site.path_state.write_bytes(b'{"current":null,' + site.path_state.read_bytes()[1:])
    elif change == "journal":
        site.path_state.with_name("pending.json").mkdir()
    else:
        link = site.path_state.parent / "linked-site"
        link.symlink_to(site.path_state.parent)
        site.path_state = link / "releases.json"
    with pytest.raises(ValueError):
        plan(site, site.base)


def test_missing_origin_or_base_is_a_hold_never_an_empty_build(site):
    head = materials.change(site.repo, DATA)
    site.bases.clear()
    assert plan(site, head)["blocked"] == {"worker-data": ["unbound:PYTHON_IMAGE"]}
    materials.release(site, None)
    unknown = plan(site, head)
    assert unknown["decision"] == "hold" and unknown["blocked"] == {"worker-data": ["unknown-build-commit"]}
    assert not unknown["rebuild"]


def test_cli_check_is_independent_of_ambient_approval_or_default_branch(site, capsys):
    args = ["--state", str(site.path_state), "--inputs", str(site.order), "--inputs-sha256", site.pin,
            "--expect-main", site.base, "--python-image", site.image.ref]
    assert handoff.main(args) == 0
    output = json.loads(capsys.readouterr().out)
    assert output == plan(site, site.base)
    materials.release(site, None)
    assert handoff.main(args) == 1
    assert json.loads(capsys.readouterr().out)["decision"] == "hold"
    with pytest.raises(SystemExit, match="2"):
        handoff.main(args + ["--expect-main", "a" * 40])
