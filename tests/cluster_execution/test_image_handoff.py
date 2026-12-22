"""A new main commit or site revision invalidates a local update before work starts."""

from hashlib import sha256
import json
from pathlib import Path
import shutil

import pytest

from scripts.dev import build_capability_image as build, check_offline_build as offline, image_handoff as handoff
from scripts.dev import release_chart
from . import test_check_offline_build as materials
from .test_plan_image_updates import commit


batch = materials.batch
DATA = "local_platform/data_assets/worker.py"
CHART = "config/kubernetes/chart/values.yaml"
EXAMPLE = "config/kubernetes/cluster.example.json"
CPU_SEED = "config/kubernetes/workstation-cpu.example.json"
CAPACITY = "config/kubernetes/workstation-storage.example.json"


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
    ([CPU_SEED, CAPACITY], "noop"), ([CPU_SEED, DATA], "build"), ([CAPACITY, CHART], "deployment-review"),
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


@pytest.mark.parametrize("directory", ["migrations", "identity_migrations"])
def test_schema_change_needs_review_only_until_the_control_image_has_caught_up(site, directory):
    updates = materials.updates
    catalog = materials.inventory.read(site.repo / updates.CATALOG)
    catalog["control"] = dict(dockerfile=updates.IMAGES + "Dockerfile.platform", target="control")
    locks = site.repo / updates.LOCKS
    wheel = (locks / "local.lock.txt").read_text().splitlines()[0] + "\n"
    # Keep the preflight on its synthetic catalog, independent of the real database packages.
    package = materials.inventory.read(site.catalog)
    package["items"]["two"] = dict(package["items"]["one"], filename="driver-1-py3-none-any.whl")
    inputs = materials.inventory.read(site.order)
    inputs["catalog_sha256"] = materials.save(site.catalog, materials.raw(package))
    site.pin = materials.save(site.order, materials.raw(inputs))
    base = commit(site.repo, **{updates.CATALOG: json.dumps(catalog), updates.LOCKS + "postgres.lock.txt": wheel,
                               updates.LOCKS + "artifacts.lock.txt": wheel.replace("foo==", "driver==")})
    state = materials.inventory.read(site.path_state)
    state["current"]["images"]["control"] = dict(
        source="site/control@sha256:" + "2" * 64, tag="r2", source_commit=base,
        recipe=catalog["control"]["dockerfile"] + "#control")
    materials.inventory.write(site.path_state, state)
    sql = f"local_platform/persistence/{directory}/024_new.sql"
    head = commit(site.repo, **{sql: "SELECT 2;"})
    result = plan(site, head)
    assert result["decision"] == "deployment-review" and result["deployment_paths"] == [sql]
    assert result["rebuild"] == ["control"] and not result["built"]
    # A worker from the previous release must not reintroduce a completed migration.
    state["current"]["images"]["control"].update(source="site/control@sha256:" + "3" * 64, source_commit=head)
    materials.inventory.write(site.path_state, state)
    assert plan(site, head)["decision"] == "noop"


def chart_revisions(site):
    # Images may remain pinned to this commit through a later chart-only release.
    old = commit(site.repo, **{CHART: "replicas: 1\n", "config/kubernetes/chart/Chart.yaml": "name: test\n",
                              "config/kubernetes/chart/templates/job.yaml": "kind: Job\n"})
    materials.release(site, old)
    return commit(site.repo, **{CHART: "replicas: 2\n"})


def confirmed_chart(site, source):
    from scripts.dev import site_chart

    release = json.loads(site.path_state.read_bytes())["current"]
    observed = {"revision": release["revision"], "configMapUID": "accepted", "imageBindingsDigest": "sha256:" + "a" * 64,
                "readyPods": {key: ["ready"] for key in ("api", "web", "orchestrator")}}
    observed["appliedChart"] = site_chart.receipt(site.repo, site.path_state.parent, release, observed,
                                                   source, release_chart.identity(site.repo, source, {}))
    path = site.path_state.with_name("observed-r2.json")
    path.write_text(json.dumps(observed))
    return path


def test_confirmed_chart_alone_does_not_require_another_review_of_old_image_inputs(site):
    source = chart_revisions(site)
    head = commit(site.repo, **{DATA: "updated\n"})
    legacy = plan(site, head)
    assert legacy["decision"] == "deployment-review" and legacy["deployment_paths"] == [CHART]
    observed = confirmed_chart(site, source)
    current = plan(site, head)
    assert current["decision"] == "build" and current["deployment_paths"] == []
    assert current["rebuild"] == legacy["rebuild"] and current["roles"] == legacy["roles"]
    assert current["applied_chart"]["observed_sha256"] == sha256(observed.read_bytes()).hexdigest()
    assert current["applied_chart"]["source_commit"] == source
    assert "configMapUID" not in json.dumps(current)
    other = "config/kubernetes/site-input.json"
    latest = commit(site.repo, **{other: "{}\n"})
    assert plan(site, latest)["deployment_paths"] == [other]


def test_reverting_a_confirmed_chart_is_a_change_even_when_all_images_have_the_old_chart(site):
    source = chart_revisions(site)
    head = commit(site.repo, **{CHART: "replicas: 1\n"})
    assert plan(site, head)["decision"] == "noop"
    confirmed_chart(site, source)
    result = plan(site, head)
    assert result["decision"] == "deployment-review" and result["deployment_paths"] == [CHART]
    assert not result["rebuild"]


@pytest.mark.parametrize("fault", ["site", "revision", "ledger", "chart", "uid", "bindings", "pods", "link", "race"])
def test_stale_chart_confirmation_cannot_suppress_a_review(site, fault, monkeypatch):
    head = chart_revisions(site)
    path = confirmed_chart(site, head)
    info = json.loads(path.read_bytes())
    if fault == "race":
        check = offline.check

        def change(*args, **kwargs):
            report = check(*args, **kwargs)
            path.write_text(path.read_text() + "\n")
            return report

        monkeypatch.setattr(offline, "check", change)
    elif fault == "link":
        path.rename(path.with_suffix(".other"))
        path.symlink_to(path.with_suffix(".other"))
    else:
        if fault in {"site", "chart", "ledger"}:
            key = {"site": "site_sha256", "chart": "chart_sha256", "ledger": "release_sha256"}[fault]
            info["appliedChart"][key] = "f" * 64
        elif fault == "revision":
            info["revision"] = "r3"
        elif fault == "uid":
            info["configMapUID"] = "unrelated"
        elif fault == "bindings":
            info["imageBindingsDigest"] = "sha256:" + "b" * 64
        elif fault == "pods":
            info["readyPods"]["web"] = []
        path.write_text(json.dumps(info))
    with pytest.raises(ValueError, match="chart|Chart|readback"):
        plan(site, head)


def test_a_primary_chart_cannot_confirm_an_auxiliary_that_may_have_skipped_its_upgrade(site):
    from scripts.dev import site_chart

    head = chart_revisions(site)
    info = json.loads(confirmed_chart(site, head).read_bytes())
    old = info.pop("appliedChart")
    info["auxiliaryHelm"] = {"unsupported": {}}
    release = json.loads(site.path_state.read_bytes())["current"]
    with pytest.raises(ValueError, match="chart"):
        site_chart.receipt(site.repo, site.path_state.parent, release, info, head, old["chart_sha256"])


def test_chart_confirmation_is_part_of_the_event_even_when_changes_are_identical(site):
    head = chart_revisions(site)
    path = confirmed_chart(site, head)
    event = plan(site, head)
    assert event["decision"] == "noop"
    location = path.with_name("handoff.json")
    location.write_text(json.dumps(event))
    path.write_text(path.read_text() + "\n")
    assert plan(site, head)["event_id"] != event["event_id"]
    with pytest.raises(ValueError, match="stale"):
        plan(site, head, verify=location)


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
