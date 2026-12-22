"""A local main event must still own the same site handoff after the offline suite."""

from hashlib import sha256
import json
from pathlib import Path

import pytest

from scripts.dev import catalog_chain, verified_main_event as flow
from . import test_local_main_event as base
from .test_plan_image_updates import commit
from .test_regression_roles import make_test_store

batch, stage, site, update = base.batch, base.stage, base.site, base.update


@pytest.fixture
def workstation(update, tmp_path, monkeypatch):
    w = update
    w.tests = tmp_path / "private"
    w.tests.mkdir(mode=0o700)
    w.executed = []
    w.fault = None
    w.args = w.cli[:]
    pos = w.args.index("--regression")
    del w.args[pos:pos + 3]
    chain = tmp_path / "tools.json"
    _, pin = w.options["inputs"]
    chain.write_bytes(catalog_chain.encode(pin, w.options["extensions"][:1]))
    w.args += ["--test-root", str(w.tests), "--test-peak-bytes", "20", "--test-cache-limit-bytes", "200",
               "--test-catalog-chain", str(chain), sha256(chain.read_bytes()).hexdigest(),
               "--panda-repository", str(tmp_path / "panda"), "--maniskill-wheel", str(tmp_path / "locked.whl")]

    def suite(root, test):
        # Exercise the actual runner boundary before substituting the Docker execution.
        flow.runner._check_output(root, test)
        command = flow.runner._command(test.output / "work", test.output / "results", test, "test-image")
        assert "--network=none" in command
        assert command[command.index("-m") + 1:] == [
            "scripts.dev.local_regression", "--commit", test.commit, "--output", "/results/suite", "--reports-only",
        ]
        assert all("/service-inputs" not in arg for arg in command)
        mount = flow.runner.regression_tools.MOUNT
        assert any(f"dst={mount},readonly" in arg for arg in command) == test.include_tools
        w.executed.append(test.commit)
        test.output.mkdir(mode=0o700)
        if w.fault == "busy":
            raise BlockingIOError("busy engine")
        w.results = test.output
        (test.output / "results").mkdir()
        _, digest = base.regression(root, test.commit, test.output / "results/suite")
        if w.fault == "retirement":
            raise ValueError("cleanup interrupted")
        tree = flow.runner.suite._tree(root, test.commit)
        w.test_inputs = test.inputs
        inputs, store = flow.single.offline.open_inputs(Path(test.inputs[0]), test.inputs[1])
        additions = flow.single.offline.catalog_extensions(test, *test.inputs)
        initial = store.root / inputs["material_catalog"]
        manifest, _, keys = flow.single.offline.extended_catalog(initial, store, additions)
        materials = dict(source_commit=test.commit, catalog_chain=keys,
                         catalog_path=str(manifest.relative_to(store.root)),
                         local_bases=dict(inputs_sha256=test.inputs[1]))
        if w.fault == "image-catalog":
            materials["catalog_chain"] = [keys[0], w.options["extensions"][0][1]]
        elif w.fault == "catalog-path":
            materials["catalog_path"] = inputs["material_catalog"]
        elif w.fault == "test-inputs":
            materials["local_bases"]["inputs_sha256"] = "0" * 64
        data = dict(materials=materials, source=dict(tree=tree, commit=test.commit),
                    fixtures=dict(source_commit=test.commit))
        if test.panda_from_catalog and w.fault != "missing":
            assert test.panda_repository is None
            data["fixtures"].update(panda_materials=w.panda, panda_revision=w.panda["revision"])
            if w.fault == "panda":
                data["fixtures"]["panda_materials"] = dict(w.panda, sha256="f" * 64)
        if test.include_tools and w.fault != "missing":
            data["tools"] = flow.runner.regression_tools.identity(root, test.commit)
        if w.fault in {"wrong", "unexpected"}:
            data["tools"] = {"lock_sha256": "b" * 64, "files": {"helm": "a" * 64}}
        inputs_pin = flow.runner._write(test.output / "inputs.json", data)
        before = dict(builder="default", image_rows=1, image_rows_sha256="a" * 64)
        outcome = dict(schema="sim-platform-offline-regression.v1", source_commit=test.commit, source_tree=tree,
                       inputs_sha256=inputs_pin, image_retired=w.fault != "stuck", images_before=before,
                       images_after=before, passed=3, skipped=1, receipt_sha256=digest,
                       test_network="none", qualified=False, deployed=False)
        pin_out = flow.runner._write(test.output / "runner.json", outcome)
        if w.fault == "main":
            commit(root, **{"docs/new.md": "tip"})
        elif w.fault == "ledger":
            w.path.write_bytes(w.path.read_bytes() + b" ")
        elif w.fault == "pause":
            with flow.events.site.writer(w.path.parent):
                flow.events.site.pause(w.path.parent, "rollback", "r2")
        elif w.fault == "pending":
            w.path.with_name("pending.json").write_text("{}")
        elif w.fault == "journal":
            w.path.with_name("prepared-site-journal.json").write_text("{}")
        return dict(outcome, runner_sha256=pin_out)

    monkeypatch.setattr(flow.runner, "run", suite)
    return w


def call(w, capsys, *args, expected=0):
    assert flow.main(w.args + list(args)) == expected
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def separate_store(workstation, stage, tmp_path):
    w = workstation
    w.test_store = tmp_path / "test-store"
    w.order, chain, checksum, _ = make_test_store(stage, w.test_store, "py3-none-any")
    w.addition, = json.loads(chain.read_bytes())["extensions"]
    pos = w.args.index("--test-catalog-chain")
    w.args[pos:pos + 3] = ["--test-inputs", str(w.order), stage.pin, "--test-catalog-chain", str(chain), checksum]
    return w


@pytest.mark.parametrize("extended", [True, False])
def test_separate_test_transfer_never_changes_the_image_catalog(separate_store, capsys, extended):
    w = separate_store
    source, pin = w.options["inputs"]
    initial = json.loads(w.order.read_bytes())["catalog_sha256"]
    expected = [initial, w.addition["sha256"]] if extended else [initial]
    pos = w.args.index("--test-catalog-chain")
    if not extended:
        del w.args[pos:pos + 3]
    built = call(w, capsys, "--build")
    assert built["decision"] == "built" and w.test_inputs == [str(w.order), pin]
    selection = json.loads((w.results / "completed.json").read_bytes())["selection"]
    assert selection["inputs_sha256"] == pin and selection["catalog_chain"] == expected
    anchor = w.anchor / built["event_id"]
    request = json.loads((anchor / "request.json").read_bytes())["request"]
    assert request["inputs"] == [source, pin] and request["extend_catalog"] == [list(w.options["extensions"][0])]
    handoff = json.loads((anchor / "handoff.json").read_bytes())
    assert handoff["catalog_chain"] == [initial, w.options["extensions"][0][1]]
    again = call(w, capsys, "--build")
    assert again["regression"] == "reused" and again["main_completion"] == built["main_completion"]
    if extended:
        del w.args[pos:pos + 3]
        with pytest.raises(SystemExit):
            call(w, capsys, "--build")
        assert "requires its original offline regression" in capsys.readouterr().err
    assert len(w.executed) == 1 and len(w.calls) == 4


@pytest.mark.parametrize("fault", [
    "digest", "different", "catalog", "shared", "build-output", "test-output", "scratch",
])
def test_invalid_test_transfer_rejected_before_running(separate_store, capsys, fault):
    w = separate_store
    if fault in {"digest", "different"}:
        w.order.write_bytes(w.order.read_bytes() + b" ")
        if fault == "different":
            w.args[w.args.index("--test-inputs") + 2] = sha256(w.order.read_bytes()).hexdigest()
    elif fault == "catalog":
        # The same batch name exists in both stores, with different contents.
        chain = w.tests.parent / "tools.json"
        pos = w.args.index("--test-catalog-chain")
        w.args[pos + 1:pos + 3] = base.cases.pin(chain)
    elif fault == "shared":
        pos = w.args.index("--test-inputs")
        w.args[pos:pos + 6] = ["--test-inputs", *w.options["inputs"]]
    elif fault == "scratch":
        w.args.extend(["--scratch-directory", str(w.test_store / "manifests")])
    else:
        store = w.test_store if fault == "test-output" else Path(w.options["inputs"][0]).parents[2]
        path = store / "outputs"
        path.mkdir(mode=0o700)
        w.args.extend(["--test-root", str(path)])
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert not w.executed and not w.calls and not w.anchor.exists()


@pytest.mark.parametrize("fault", ["image-catalog", "catalog-path", "test-inputs"])
def test_separate_test_receipt_must_match_the_selected_materials(separate_store, capsys, fault):
    w = separate_store
    w.fault = fault
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert not (w.results / "completed.json").exists() and not w.calls and not w.anchor.exists()


def test_release_candidates_cannot_share_the_test_transfer(separate_store, capsys, tmp_path):
    w = separate_store
    budget = dict.fromkeys(flow.events.main_release.store.budget.LIMITS, 1)
    limits = base.cases.engine.write(tmp_path / "store-limits", budget)
    with pytest.raises(SystemExit):
        call(w, capsys, "--build", "--prepare-release", str(w.test_store), "--store-limits", *limits,
             "--site", *w.peaks, "--accepted-values", *w.peaks, "--observed-sha256", "0" * 64,
             "--max-tar-bytes", "1", "--store-min-free-bytes", "0")
    assert "separate from test materials" in capsys.readouterr().err
    assert not w.executed and not w.calls and not w.anchor.exists()


@pytest.mark.parametrize("fault", [None, "missing", "panda"])
def test_panda_pack_binds_the_test_selection_and_original_gate(workstation, capsys, monkeypatch, fault):
    w = workstation
    w.panda = dict(sha256="a" * 64, revision="b" * 40)
    monkeypatch.setattr(flow.runner.regression_fixtures, "panda_materials", lambda root, commit, store: w.panda)
    w.fault = fault
    original = w.args[:]
    pos = w.args.index("--panda-repository")
    w.args[pos:pos + 2] = ["--panda-from-catalog"]
    if fault:
        with pytest.raises(SystemExit):
            call(w, capsys, "--build")
        assert not (w.results / "completed.json").exists() and not w.calls
        return
    assert call(w, capsys, "--build")["regression"] == "passed"
    assert json.loads((w.results / "completed.json").read_bytes())["selection"]["panda_materials"] == w.panda
    assert call(w, capsys, "--build")["regression"] == "reused"
    w.args = original
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert len(w.executed) == 1 and len(w.calls) == 4


@pytest.mark.parametrize("fault", [None, "missing", "wrong", "unexpected"])
def test_tool_selection_binds_the_actual_test_inventory_and_cannot_replace_a_claim(
    workstation, capsys, monkeypatch, fault,
):
    w = workstation
    expected = dict(lock_sha256="b" * 64, files={"helm": "d" * 64})
    monkeypatch.setattr(flow.runner.regression_tools, "identity", lambda root, commit: expected)
    w.fault = fault
    mode = [] if fault == "unexpected" else ["--include-tools"]
    if fault:
        with pytest.raises(SystemExit):
            call(w, capsys, "--build", *mode)
        assert not (w.results / "completed.json").exists() and not w.calls
        return
    built = call(w, capsys, "--build", *mode)
    assert built["regression"] == "passed" and not built["deployed"]
    assert json.loads((w.results / "completed.json").read_bytes())["selection"]["tools"] == expected
    repeated = call(w, capsys, "--build", *mode)
    assert repeated["regression"] == "reused" and repeated["main_completion"] == built["main_completion"]
    # Reusing this event with a reduced gate must neither start a second suite nor accept the first one.
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert len(w.executed) == 1 and len(w.calls) == 4


def test_resume_does_not_run_a_fresh_regression_or_claim_an_event(workstation, capsys):
    w = workstation
    with pytest.raises(SystemExit):
        call(w, capsys, "--build", "--resume", "unrelated", "0" * 64)
    assert "original claimed main event" in capsys.readouterr().err
    assert not w.executed and not w.calls and not list(w.tests.iterdir()) and not w.anchor.exists()


def from_local_main(w):
    assert w.args[:2] == ["--expect-main", w.commit]
    w.args[:2] = ["--from-local-main"]


def test_trusted_checkout_pins_one_local_commit_and_repeats_the_same_event(workstation, capsys):
    w = workstation
    exact = call(w, capsys)
    from_local_main(w)
    sampled = call(w, capsys)
    assert sampled == exact and sampled["source_commit"] == w.commit
    assert not w.executed and not w.calls
    built = call(w, capsys, "--build")
    replay = call(w, capsys, "--build")
    assert built["source_commit"] == replay["source_commit"] == w.commit
    assert exact["event_id"] == built["event_id"] == replay["event_id"]
    assert built["decision"] == "built" and replay["decision"] == "reuse"
    assert replay["duplicate"] and not replay["deployed"] and w.executed == [w.commit]


@pytest.mark.parametrize("fault", ["detached", "topic", "untracked", "tracked", "index", "both", "resume"])
def test_checkout_mode_rejects_unreviewed_sources_before_tests(workstation, capsys, fault):
    w = workstation
    from_local_main(w)
    git = flow.single.updates.git
    if fault in ("detached", "topic"):
        git(w.repo, "checkout", "--quiet", *(["--detach"] if fault == "detached" else ["-b", "topic"]))
    elif fault == "untracked":
        (w.repo / "uncommitted.py").write_text("draft")
    elif fault in ("tracked", "index"):
        (w.repo / "local_platform/shared.py").write_text("draft")
        if fault == "index":
            git(w.repo, "add", "local_platform/shared.py")
    elif fault == "both":
        w.args += ["--expect-main", w.commit]
    elif fault == "resume":
        w.args += ["--resume", str(w.repo / "receipt"), "a" * 64]
    with pytest.raises(SystemExit) as failure:
        call(w, capsys, "--build")
    assert failure.value.code == 2
    assert not w.executed and not w.calls and not list(w.tests.iterdir())
    assert not (w.path.parent / "main-events").exists()


@pytest.mark.parametrize("move", ["branch", "new-main", "dirty"])
def test_checkout_mode_detects_changes_during_regression_before_claim(workstation, capsys, monkeypatch, move):
    w = workstation
    from_local_main(w)
    suite = flow.runner.run

    def change(root, test):
        result = suite(root, test)
        if move == "branch":
            flow.single.updates.git(root, "checkout", "--quiet", "-b", "different")
        elif move == "dirty":
            (root / "new.txt").write_text("draft")
        else:
            commit(root, **{"docs/newer.md": "new commit"})
        return result

    monkeypatch.setattr(flow.runner, "run", change)
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert w.executed == [w.commit] and not w.calls
    assert not (w.path.parent / "main-events").exists()


def test_preview_is_read_only_and_duplicate_checks_reuse_both_results(workstation, capsys):
    w = workstation
    initial = call(w, capsys)
    assert initial["decision"] == "build" and initial["regression"] == "not-run"
    assert not w.executed and not w.calls and not list(w.tests.iterdir())
    built = call(w, capsys, "--build")
    assert built["decision"] == "built" and built["regression"] == "passed"
    assert not built["deployed"] and built["event_id"] == initial["event_id"]
    again = call(w, capsys, "--build")
    assert again["decision"] == "reuse" and again["regression"] == "reused"
    assert again["regression_sha256"] == built["regression_sha256"]
    assert "main_completion" not in initial
    assert again["main_completion"] == built["main_completion"]
    assert built["main_completion"][1:] == [str(w.results / "results/suite/regression.json"), built["regression_sha256"]]
    extended = call(w, capsys, "--build", *base.extend_unrelated(w))
    assert extended["duplicate"] and extended["event_id"] == built["event_id"]
    assert w.executed == [w.commit] and w.calls == ["stage", "stage", "build", "build"]


@pytest.mark.parametrize("maximum", [19, 20])
def test_capacity_retry_preserves_the_gate_and_pinned_build(workstation, capsys, tmp_path, maximum):
    w, engine = workstation, base.cases.engine
    limits = engine.write(tmp_path / "tight", dict(engine.LIMITS, max_logical_bytes=maximum))
    _, _, path, *_ = w.options["receipts"][0]
    saved = base.cases.ledger.read(path)
    w.tags[saved["local_tag"]] = saved["local_id"]
    old = engine.name().replace(engine.COMMIT[:12], w.commit[:12])
    w.tags[old] = engine.OTHER
    args = ["--build", "--limits", *limits, "--existing", *base.cases.pin(path)]
    held = call(w, capsys, *args, expected=1)
    assert held["blockers"] == ["max_logical_bytes"] and held["regression"] == "passed" and not w.calls
    del w.tags[old]
    if maximum == 19:  # One required image plus one new output still need 20 bytes.
        assert call(w, capsys, *args, expected=1) == dict(held, regression="reused", duplicate=True)
        assert not w.calls
    else:
        assert not held["claimed"]
        built = call(w, capsys, *args)
        assert built["event_id"] == held["event_id"] and built["regression"] == "reused"
        assert built["decision"] == "built" and w.calls == ["stage", "stage", "build"]
    assert w.executed == [w.commit] and w.tags[saved["local_tag"]] == saved["local_id"]


@pytest.mark.parametrize("fault", ["main", "pause", "ledger", "pending", "journal", "stuck", "busy", "retirement"])
def test_failed_runner_or_changed_authority_never_claims(workstation, capsys, fault):
    w = workstation
    w.fault = fault
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    if fault in ("stuck", "busy", "retirement"):
        w.fault = None
        with pytest.raises(SystemExit):
            call(w, capsys, "--build")
    assert len(w.executed) == 1 and not w.anchor.exists() and not w.calls


@pytest.mark.parametrize("name", ["runner.json", "inputs.json", "results/suite/pytest.log",
                                  "results/suite/regression.json", "completed.json"])
def test_incomplete_or_changed_local_gate_blocks_replay(workstation, capsys, name):
    w = workstation
    assert call(w, capsys, "--build")["decision"] == "built"
    file = w.results / name
    if name == "completed.json":
        file.rename(w.results / "incomplete")
    else:
        file.write_bytes(file.read_bytes() + b" ")
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert len(w.executed) == 1 and len(w.calls) == 4


@pytest.mark.parametrize("change", ["chart", "noop", "receipt", "cost", "test-chain", "journal", "journal-link"])
def test_preflight_does_not_start_unnecessary_tests(workstation, capsys, change):
    w = workstation
    if change in ("chart", "noop"):
        flow.single.build.git(w.repo, "rm", "--quiet", "local_platform/shared.py")
        w.args[1] = commit(w.repo, **({base.handoffs.CHART: "replicas: 1\n"} if change == "chart" else {}))
        result = call(w, capsys, "--build", expected=int(change == "chart"))
        assert result["decision"] == ("deployment-review" if change == "chart" else "noop")
    else:
        if change == "receipt":
            w.args.extend(["--regression", "old", "0" * 64])
        elif change == "test-chain":
            w.args[w.args.index("--test-catalog-chain") + 2] = "0" * 64
        elif change == "journal":
            w.path.with_name("prepared-site-journal.json").write_text("{}")
        elif change == "journal-link":
            w.path.with_name("prepared-site-journal.json").symlink_to("missing.json")
        else:
            w.args.extend(["--test-peak-bytes", "-1"])
        with pytest.raises(SystemExit):
            call(w, capsys, "--build")
    assert not w.executed and not w.calls and not w.anchor.exists()


def test_another_valid_gate_cannot_replace_the_original_claim(workstation, capsys, tmp_path):
    w = workstation
    assert call(w, capsys, "--build")["decision"] == "built"
    alternate = tmp_path / "second"
    base.regression(w.repo, w.commit, alternate)
    (alternate / "pytest.log").write_text("independent successful rerun")
    record = flow.runner.suite._evidence(alternate, w.commit, flow.runner.suite._tree(w.repo, w.commit))
    pair = base.cases.engine.write(alternate / flow.runner.suite.RECEIPT, record)
    pos = w.cli.index("--regression") + 1
    w.cli[pos:pos + 2] = pair
    with pytest.raises(SystemExit):
        base.invoke(w, capsys)
    assert len(w.calls) == 4


def test_no_second_test_after_missing_original_gate(workstation, capsys, tmp_path):
    w = workstation
    assert call(w, capsys, "--build")["decision"] == "built"
    new = tmp_path / "fresh"
    new.mkdir(mode=0o700)
    w.args.extend(["--test-root", str(new)])
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert not list(new.iterdir()) and len(w.executed) == 1 and len(w.calls) == 4


@pytest.mark.parametrize("folder", ["git", "source", "materials", "link"])
def test_test_cache_cannot_be_supplied_from_the_checkout_or_store(workstation, capsys, folder):
    w = workstation
    if folder == "link":
        path = w.tests.with_name("link")
        path.symlink_to(w.tests, target_is_directory=True)
    else:
        parent = {"git": w.repo / ".git", "source": w.repo, "materials": Path(w.options["inputs"][0]).parents[2]}
        path = parent[folder] / "untrusted"
        path.mkdir(mode=0o700)
    w.args.extend(["--test-root", str(path)])
    with pytest.raises(SystemExit):
        call(w, capsys, "--build")
    assert not w.executed and not w.anchor.exists()


main_cache = base.main_cache


def test_controlled_cache_probe_runs_no_publishable_build(main_cache, workstation, capsys):
    commands, _ = main_cache
    w = workstation
    result = call(w, capsys, "--cache-only", "40")
    assert result["decision"] == "cache-only" and result["regression"] == "passed"
    assert not result["claimed"] and not result["deployed"] and len(commands) == 2
    assert not w.anchor.exists()
