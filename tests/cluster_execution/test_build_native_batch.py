"""Native candidate cache batches use pinned inputs and never activate a site."""

import argparse
from contextlib import nullcontext

import pytest

from scripts.dev import build_native_batch as batch, run_candidate_tool as tools


PIN = "a" * 64
COMMIT = "b" * 40
ROLE = "policy-openvla-oft"


def profile():
    manifest = {"batch": "common-1", "sha256": PIN}
    return dict(schema=batch.PROFILE, catalog=manifest, base_inputs=manifest,
                libero_catalog=dict(manifest, batch="original-libero"), products_sha256=PIN, fork_repack_sha256=PIN,
                torch_cuda_arch_list="8.9", peak_bytes={role: 4000 for role in batch.ROLES})


def file(directory, name, value):
    path = directory / name
    return path, batch.write(path, value)


def request(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    limits = dict(max_tags=20, max_ids=20, max_logical_bytes=100000, max_role_builds=1,
                  max_role_checks=0, reserve_bytes=1000)
    return argparse.Namespace(library=library, scratch_directory=tmp_path, commit=COMMIT, role=[ROLE],
                              scratch_free_bytes=1000, max_base_tar_bytes=8000, output=tmp_path / "initial",
                              profile=file(tmp_path, "site.json", profile()), limits=file(tmp_path, "limits.json", limits),
                              cache_only=10000, since=None)


def receipt(role, pin):
    state = dict(image_rows=3, image_rows_sha256=PIN, builder="local", cache_upper_bytes=1000)
    return dict(schema="sim-platform-native-candidate.v1", role=role, target=batch.candidate.TARGETS[role],
                source_commit=COMMIT, review_sha256=pin, release_eligible=False, loaded=False, local_tag=None,
                before=state, after=dict(state, cache_upper_bytes=1100), cache_limit_bytes=10000, peak_bytes=4000,
                solve=dict(builder="local", build_ref="local/example/1"))


@pytest.fixture
def events(monkeypatch):
    seen = []

    def changes(root, commit, *, roles, initial, base):
        assert initial == (base is None)
        row = dict(action="hold", blocker="no-independent-build", paths=[]) if initial else dict(action="unchanged", paths=[])
        return dict(source_commit=commit, roles=dict.fromkeys(roles, row))

    def prepare(role, options, profile, paths, restored, scratch):
        seen.append(("review", role))
        review = file(options.output, role + ".review.json", dict(role=role, source_commit=COMMIT))
        return argparse.Namespace(role=role, review=review)

    def solve(options, fd, temp):
        assert fd == 123 and temp.is_dir()
        seen.append(("cache", options.role))
        return receipt(options.role, options.review[1])

    monkeypatch.setattr(batch, "checkout", lambda _: None)
    monkeypatch.setattr(batch, "ancestor", lambda prev, target: None)
    monkeypatch.setattr(batch.updates, "plan", changes)
    monkeypatch.setattr(batch, "prepare", prepare)
    monkeypatch.setattr(batch.candidate, "solve", solve)
    monkeypatch.setattr(batch.staged, "serial", lambda folder: nullcontext(123))
    return seen


def test_profile_preserves_original_catalog_and_uses_only_relative_batch_names(tmp_path):
    assert "build_native_batch" in tools.COMMANDS
    assert batch.ROLES == batch.products.SELECTION.keys() | {ROLE} == batch.updates.NATIVE_PROPOSALS
    root = tmp_path / "offline"
    values = batch.inputs(root, profile())
    assert values["libero"][0].parent.name == "original-libero"
    assert values["catalog"][0].parent.name == "common-1"
    assert values["products"] == (root / "manifests" / ("products-" + PIN) / "index.json", PIN)


@pytest.mark.parametrize("bad", ["/etc", "a/b", "..", ".", "x:0", "q\n", "untrusted/", ""])
def test_profile_rejects_paths(tmp_path, bad):
    spec = profile()
    spec["libero_catalog"]["batch"] = bad
    with pytest.raises(ValueError):
        batch.inputs(tmp_path, spec)


@pytest.mark.parametrize("field,value", [
    ("schema", "other"), ("extra", "/tmp"), ("products_sha256", "v1"), ("torch_cuda_arch_list", "bad"),
    ("fork_repack_sha256", "1" * 63), ("peak_bytes", {}), ("peak_bytes", dict.fromkeys(batch.ROLES, True)),
])
def test_incomplete_or_mutable_profile_cannot_be_accepted(tmp_path, field, value):
    with pytest.raises(ValueError):
        batch.inputs(tmp_path, dict(profile(), **{field: value}))


def test_offline_review_never_contacts_engine_or_authorizes_incremental_replacement(tmp_path, events, monkeypatch):
    args = request(tmp_path)
    args.cache_only = None
    monkeypatch.setattr(batch.staged, "serial", lambda _: pytest.fail("engine was consulted"))
    summary, pin = batch.run(args)
    assert events == [("review", ROLE)]
    assert not summary["deployed"] and not summary["release_eligible"]
    args.since = args.output / "summary.json", pin
    args.output = tmp_path / "new"
    args.cache_only = 10000
    with pytest.raises(ValueError, match="intact previous"):
        batch.run(args)
    assert not args.output.exists()


def test_compare_reuses_only_verified_receipts_and_checks_all_bytes(tmp_path, events):
    args = request(tmp_path)
    first, pin = batch.run(args)
    assert events == [("review", ROLE), ("cache", ROLE)]
    assert first["roles"][ROLE]["action"] == "cache"
    args.since = args.output / "summary.json", pin
    args.output = tmp_path / "repeat"
    repeat, pin = batch.run(args)
    assert repeat["roles"][ROLE]["action"] == "reuse" and len(events) == 2
    assert repeat == batch.staged.pinned(args.output / "summary.json", pin)
    args.since = args.output / "summary.json", pin
    (args.output / (ROLE + ".cache.json")).write_bytes(b"{}")
    args.output = tmp_path / "third"
    with pytest.raises(ValueError, match="changed"):
        batch.run(args)
    assert not args.output.exists()


@pytest.mark.parametrize("failure", ["review", "cache", "checkout", "engine"])
def test_no_completed_summary_if_another_role_or_the_checkout_fails(tmp_path, monkeypatch, events, failure):
    args = request(tmp_path)
    args.role.append("policy-openpi")
    monkeypatch.setattr(batch.products, "restore", lambda *a: {})
    prepare, solve = batch.prepare, batch.candidate.solve

    def check(role, *rest):
        result = prepare(role, *rest)
        if failure == "review" and len(events) == 2:
            raise ValueError("missing input")
        return result

    def execute(options, *rest):
        result = solve(options, *rest)
        if failure == "cache" and len(events) == 4:
            result["after"]["image_rows"] += 1
        if failure == "engine" and len(events) == 4:
            result["before"]["image_rows"] = result["after"]["image_rows"] = 4
        return result

    def checkout(_):
        if failure == "checkout" and len(events) == 4:
            raise ValueError("changed")

    monkeypatch.setattr(batch, "checkout", checkout)
    monkeypatch.setattr(batch, "prepare", check)
    monkeypatch.setattr(batch.candidate, "solve", execute)
    with pytest.raises(ValueError):
        batch.run(args)
    assert [step for step, _ in events] == ["review"] * 2 + ["cache"] * (0 if failure == "review" else 2)
    assert (args.output / "request.json").is_file() and not (args.output / "summary.json").exists()
    events.clear()  # Restore the clean checkout before testing refusal to overwrite a partial run.
    with pytest.raises(ValueError, match="fresh"):
        batch.run(args)


@pytest.mark.parametrize("fault", ["tag", "id", "builder", "loaded", "revision", "peak", "budget", "rows", "release"])
def test_no_drift_or_publication_receipts_in_cache_proof(fault):
    info = receipt(ROLE, PIN)
    if fault == "builder":
        info["after"]["builder"] = "other"
    elif fault == "rows":
        info["after"]["image_rows_sha256"] = "1" * 64
    else:
        key, change = {"id": ("local_id", "name"), "tag": ("local_tag", "tag"), "loaded": ("loaded", True),
                       "revision": ("source_commit", "C" * 40), "peak": ("peak_bytes", 33),
                       "budget": ("cache_limit_bytes", 50), "release": ("release_eligible", True)}[fault]
        info[key] = change
    with pytest.raises(ValueError, match="cache receipt"):
        batch.validate_cache(ROLE, COMMIT, PIN, info)


def test_plan_must_not_override_real_holds(monkeypatch):
    result = dict(source_commit=COMMIT, roles={ROLE: dict(action="hold", blocker="unknown-origin")})
    monkeypatch.setattr(batch.updates, "plan", lambda *a, **kw: result)
    with pytest.raises(ValueError, match="held candidate"):
        batch.selection(COMMIT, [ROLE], None)
    with pytest.raises(ValueError, match="distinct"):
        batch.selection(COMMIT, [ROLE, ROLE], None)
