"""Offline rehearsal path and one-image limit for held native targets."""

from argparse import Namespace
from hashlib import sha256
import json
from pathlib import Path

import pytest

from scripts.dev import build_native_candidate as candidate


SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
TAG = "sim-platform-build/bench-robocasa:build-20261221-gaaaaaaaaaaaa-222222222222"
LIMITS = dict(max_ids=5, max_tags=5, max_logical_bytes=600, max_role_builds=2, max_role_checks=0, reserve_bytes=20)
SAMPLE = dict(cache_upper_bytes=20, builder="default", same_filesystem=False, engine_free_bytes=200,
              scratch_free_bytes=200, image_rows=1, image_rows_sha256="image-set")
STATE = dict(ids=0, tags=0, logical_bytes=0, objects={}, roles={}, engine_ids=["other"], docker_free_bytes=200)
RC = "bench-robocasa"
OFT = "policy-openvla-oft"
LIBERO = "bench-libero"
BUDGET = Namespace(role=RC, source_receipt=Path("source"), libero_products=None, openpi_products=None,
                   peak_bytes=100, scratch_free_bytes=20, cache_only=130)


def inputs():
    references = {"PYTHON_IMAGE": "docker.io/library/python@" + DIGEST,
                  "NATIVE_PYTHON_IMAGE": "docker.io/library/python@sha256:" + "c" * 64}
    bindings = {}
    for ref in references.values():
        manifest = ref.split("@")[1]
        bindings[ref] = dict(source=ref, manifest=manifest, config=DIGEST, diff_ids=[DIGEST],
                             local_tag=candidate.docker.local_tag(manifest))
    return dict(bindings=bindings, inputs_sha256="f" * 64), references


@pytest.mark.parametrize("role,target", [(RC, "robocasa-bench"), (OFT, "oft-candidate"), (LIBERO, "libero-bench"),
                                         *candidate.openpi.TARGETS.items(), *candidate.robodojo.TARGETS.items(),
                                         ("policy-octo", "octo-candidate"), ("bench-robotwin", "robotwin-bench")])
@pytest.mark.parametrize("tag", [None, TAG])
def test_build_command_never_routes_to_a_remote_or_creates_unrequested_tags(tmp_path, tag, role, target):
    if tag:
        tag = tag.replace(RC, role)
    bindings, refs = inputs()
    cmd = candidate.command(tmp_path, "default", bindings, refs, SHA, tag, role)
    assert cmd[:3] == ["docker", "buildx", "build"]
    assert [cmd[i + 1] for i, flag in enumerate(cmd) if flag == "--ulimit"] == [
        "cpu=900:930", "data=34359738368:34359738368",
    ]
    assert {"--pull=false", "--network=none", "SIM_BUILD_OFFLINE=1", "SOURCE_COMMIT=" + SHA} <= set(cmd)
    assert not {"--pull", "--push", "--ssh", "--secret"} & set(cmd)
    assert cmd[cmd.index("--target") + 1] == target and cmd.count("--build-context") == 2
    assert cmd[-1] == str(tmp_path / "context")
    assert all("docker.io" not in arg for arg in cmd)
    for name, ref in refs.items():
        alias = "127.0.0.1:0/sim-platform-source@" + ref.split("@")[1]
        assert name + "=" + alias in cmd
        assert alias + "=docker-image://" + bindings["bindings"][ref]["local_tag"] in cmd
    if tag:
        assert cmd.count("--load") == cmd.count("--tag") == 1 and cmd[cmd.index("--tag") + 1] == tag
        assert "--output=type=cacheonly" not in cmd
    else:
        assert {"--load", "--tag"}.isdisjoint(cmd) and cmd.count("--output=type=cacheonly") == 1
    bindings["bindings"][refs["PYTHON_IMAGE"]]["local_tag"] = "docker.io/example:untrusted"
    with pytest.raises(ValueError):
        candidate.command(tmp_path, "default", bindings, refs, SHA, tag, role)


@pytest.mark.parametrize("change", [
    {"cache_upper_bytes": 31}, {"scratch_free_bytes": 119}, {"engine_free_bytes": 119},
    {"same_filesystem": True}, {"image_rows_sha256": "different"}, {"builder": "other"},
])
def test_capacity_or_builder_drift_holds_both_modes(change):
    for tag in (TAG, None):
        with pytest.raises(ValueError, match="held"):
            candidate.check_space(BUDGET, LIMITS, dict(SAMPLE, **change), STATE, tag, SAMPLE)


def test_even_a_different_existing_test_image_uses_the_only_load_slot():
    occupied = dict(STATE, roles={RC: {"build": 1}})
    with pytest.raises(ValueError, match="already exists"):
        candidate.check_space(BUDGET, LIMITS, SAMPLE, occupied, TAG)
    candidate.check_space(BUDGET, LIMITS, SAMPLE, occupied, None)
    candidate.check_space(BUDGET, LIMITS, SAMPLE, STATE, TAG)
    with pytest.raises(ValueError, match="max_tags"):
        candidate.check_space(BUDGET, dict(LIMITS, max_tags=0), SAMPLE, STATE, TAG)


@pytest.mark.parametrize("fault", ["", "extra", "alias", "parent", "role", "cache", "occupied", "capacity"])
def test_loaded_image_and_budget_are_rechecked(fault):
    image = dict(tags=[TAG], expected_metadata=True, other_aliases=0, container=False, revision=SHA, size=90)
    after = dict(SAMPLE, image_rows=2, image_rows_sha256="new")
    final = dict(STATE, ids=1, tags=1, logical_bytes=90, engine_ids=["other", DIGEST], objects={DIGEST: image})
    if not fault:
        candidate.readback(SAMPLE, after, STATE, final, BUDGET, LIMITS, SHA, TAG, DIGEST)
        return
    if fault == "extra":
        after["image_rows"] += 1
    elif fault == "alias":
        image["other_aliases"] = 1
    elif fault == "parent":
        final["engine_ids"].remove("other")
    elif fault == "role":
        image["tags"] = ["other"]
    elif fault == "cache":
        after["cache_upper_bytes"] += 101
    elif fault == "occupied":
        image["container"] = True
    else:
        after["engine_free_bytes"] = 19
    with pytest.raises(ValueError):
        candidate.readback(SAMPLE, after, STATE, final, BUDGET, LIMITS, SHA, TAG, DIGEST)


def test_cache_solve_cannot_silently_load_an_image():
    with pytest.raises(ValueError, match="cache solve"):
        candidate.readback(SAMPLE, dict(SAMPLE, image_rows=2), STATE, STATE, BUDGET, LIMITS, SHA, None, None)


def pin(root, name, data):
    path = root / name
    path.write_text(json.dumps(data))
    return path, sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("role", [RC, OFT, LIBERO])
@pytest.mark.parametrize("action", ["cache", "load", "preexisting", "build-error", "changed-review", "changed-head"])
def test_candidate_build_writes_a_separate_nonpromotable_receipt_only_after_readback(tmp_path, monkeypatch, action, role):
    destination = tmp_path / "receipt" if action != "cache" else None
    context = dict(schema="sim-platform-robocasa-simulation-context.v1")
    review = dict(source_commit=SHA, role=role)
    if role == RC:
        review["simulation_context"] = context
    elif role == LIBERO:
        review.update(schema=candidate.libero.SCHEMA, double_build_checked=True, release_eligible=False)
    else:
        review["schema"] = candidate.oft.SCHEMA
    options = Namespace(**vars(BUDGET), scratch_directory=tmp_path, max_base_tar_bytes=1024,
                        review=pin(tmp_path, "review.json", review), load_candidate=destination,
                        limits=pin(tmp_path, "limits.json", LIMITS))
    options.role = role
    if role != RC:
        options.source_receipt = None
    if role == LIBERO:
        options.libero_products = tmp_path
    if action == "changed-review":
        options.review[0].write_text("{}")
    if action == "preexisting":
        destination.mkdir()
    calls = []

    def git(_, op, *args):
        if op == "rev-parse":
            return "b" * 40 if action == "changed-head" else SHA
        return "2026-12-21" if op == "show" else ""

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert (destination / "request.json").is_file()
        assert not (destination / "verified.json").exists()
        if action == "build-error":
            raise OSError("injected")
        Path(cmd[cmd.index("--metadata-file") + 1]).write_text(json.dumps({"containerimage.digest": DIGEST}))

    def state():
        if not calls or not destination:
            return STATE
        tag = calls[0][calls[0].index("--tag") + 1]
        image = dict(tags=[tag], size=88, revision=SHA, expected_metadata=True, container=False, other_aliases=0)
        return dict(STATE, ids=1, tags=1, logical_bytes=88, objects={DIGEST: image}, engine_ids=["other", DIGEST])

    monkeypatch.setattr(candidate.build, "git", git)
    monkeypatch.setattr(candidate.offline_staging, "builder", lambda *_, **kw: None)
    monkeypatch.setattr(candidate.docker, "current_builder", lambda: "default")
    monkeypatch.setattr(candidate.build, "offline_builder", lambda *_, **kw: None)
    monkeypatch.setattr(candidate, "prepare", lambda *_: inputs())
    monkeypatch.setattr(candidate.inventory, "snapshot", state)
    monkeypatch.setattr(candidate.inventory, "cache_snapshot",
                        lambda _: dict(SAMPLE, image_rows=1 + int(bool(calls and destination))))
    monkeypatch.setattr(candidate.docker, "matches", lambda *_: True)
    monkeypatch.setattr(candidate.docker, "inspect_local", lambda _: None)
    monkeypatch.setattr(candidate.docker, "check_build", lambda *_: None)
    monkeypatch.setattr(candidate.subprocess, "run", run)
    monkeypatch.setattr(candidate.build, "_cache_build", lambda cmd, *_: calls.append(cmd) or {"seconds": 2})
    if action in ("changed-head", "changed-review", "preexisting"):
        with pytest.raises(ValueError):
            candidate.solve(options, 3, tmp_path)
        assert not calls
    elif action == "build-error":
        with pytest.raises(OSError, match="injected"):
            candidate.solve(options, 3, tmp_path)
        assert (destination / "request.json").exists() and not (destination / "verified.json").exists()
    else:
        result = candidate.solve(options, 3, tmp_path)
        assert result["release_eligible"] is False and result["loaded"] == (action == "load")
        assert len(calls) == 1 and result["role"] == role
        assert result["target"] == calls[0][calls[0].index("--target") + 1] == candidate.TARGETS[role]
        if destination:
            assert result["local_tag"].startswith("sim-platform-build/" + role + ":")
            assert json.loads((destination / "verified.json").read_bytes()) == result
            assert result["local_id"] == DIGEST
        else:
            assert "local_id" not in result and result["local_tag"] is None


@pytest.mark.parametrize("role,source,review", [
    (OFT, None, {"role": RC}), (RC, None, {"role": RC}), (OFT, "unexpected", {"role": OFT}),
    (RC, "source", {"role": RC, "simulation_context": {"schema": "wrong"}}),
    (OFT, None, {"role": OFT, "schema": "wrong"}), ("other", None, {"role": "other"}),
])
def test_wrong_role_or_source_receipt_stops_before_engine_access(monkeypatch, role, source, review):
    monkeypatch.setattr(candidate.build, "git", lambda *_: "")
    with pytest.raises(ValueError):
        candidate.validate_scope(Namespace(role=role, source_receipt=source, libero_products=None, openpi_products=None),
                                 dict(review, source_commit=SHA), SHA)


@pytest.mark.parametrize("role", [RC, OFT, LIBERO])
def test_reassembled_catalog_and_base_must_match_review(tmp_path, monkeypatch, role):
    expected = dict(catalog_sha256="c" * 64, source_commit=SHA, role=role)
    if role == LIBERO:
        expected.update(base_inputs_sha256="d" * 64, products_sha256="e" * 64)
    elif role == OFT:
        expected.update(base_inputs_sha256="d" * 64)
    else:
        expected.update(simulation_context=dict(base_inputs_sha256="d" * 64),
                        policy_source=dict(repack_sha256="r", receipt_sha256="s"))
    args = Namespace(role=role, base_inputs=tmp_path / "base", material_catalog=tmp_path / "manifest",
                     source_receipt=tmp_path / "source" if role == RC else None,
                     libero_products=tmp_path / "products" if role == LIBERO else None,
                     scratch_free_bytes=77, max_base_tar_bytes=45)
    base = (args.base_inputs, "d" * 64)
    recipe = dict(base_image="a", runtime_python_image="b")

    def store(path, digest, scratch):
        assert (path, digest, scratch) == (args.material_catalog, "c" * 64, tmp_path)
        return Namespace(root=tmp_path)

    def review_oft(store, read, commit, reserve, receipt, limit):
        assert commit == SHA and (reserve, receipt, limit) == (77, base, 45)
        return expected.copy()

    def review_libero(store, read, commit, reserve, receipt, limit, directory, checksum):
        assert (directory, checksum) == (args.libero_products, "e" * 64)
        assert commit == SHA and (reserve, receipt, limit) == (77, base, 45)
        return expected.copy()

    def review_rc(store, read, reserve, repack, original):
        assert (reserve, repack, original) == (77, "r", (args.source_receipt, "s"))
        return dict(role=RC, policy_source=expected["policy_source"], catalog_sha256=expected["catalog_sha256"])

    monkeypatch.setattr(candidate, "MaterialCatalog", store)
    monkeypatch.setattr(candidate.libero, "review", review_libero)
    monkeypatch.setattr(candidate.libero, "recipe", lambda read: recipe)
    monkeypatch.setattr(candidate.oft, "review", review_oft)
    monkeypatch.setattr(candidate.oft, "recipe", lambda read: recipe)
    monkeypatch.setattr(candidate.robocasa, "review", review_rc)
    monkeypatch.setattr(candidate.robocasa_recipe, "stage", lambda *_: expected["simulation_context"])
    monkeypatch.setattr(candidate.robocasa_recipe, "recipe", lambda read: recipe)
    monkeypatch.setattr(candidate.docker, "resolve_bindings", lambda *a: a)
    args_out = {"PYTHON_IMAGE": "a", "NATIVE_PYTHON_IMAGE": "b"}
    assert candidate.prepare(args, expected, SHA, tmp_path) == ((*base, args_out, tmp_path), args_out)
    with pytest.raises(ValueError, match="Reassembled"):
        candidate.prepare(args, dict(expected, unexpected=True), SHA, tmp_path)


@pytest.mark.parametrize("fault", ["absent", "wrong-schema", "unverified", "qualified", "mixed", "foreign", "alias"])
def test_libero_scope_rejects_unverified_or_misrouted_products(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(candidate.build, "git", lambda *_: "")
    role = OFT if fault == "foreign" else LIBERO
    review = dict(source_commit=SHA, role=role, double_build_checked=fault != "unverified",
                  release_eligible=fault == "qualified", schema=candidate.libero.SCHEMA)
    if fault in ("wrong-schema", "foreign"):
        review["schema"] = candidate.oft.SCHEMA
    products = None if fault == "absent" else tmp_path
    if fault == "alias":
        products = tmp_path / "alias"
        products.symlink_to(tmp_path)
    options = Namespace(role=role, libero_products=products, openpi_products=None,
                        source_receipt="unexpected" if fault == "mixed" else None)
    with pytest.raises(ValueError):
        candidate.validate_scope(options, review, SHA)


@pytest.mark.parametrize("role", sorted(candidate.openpi.TARGETS))
def test_openpi_roles_require_the_correct_worker_and_shared_source_receipt(monkeypatch, tmp_path, role):
    monkeypatch.setattr(candidate.build, "git", lambda *a: "")
    fork = role == "policy-openpi-robocasa"
    receipt = tmp_path / "fork.json" if fork else None
    options = Namespace(role=role, source_receipt=receipt, libero_products=None, openpi_products=tmp_path)
    review = dict(source_commit=SHA, role=role, schema=candidate.openpi.SCHEMA, policy_source={} if fork else None)
    candidate.validate_scope(options, review, SHA)
    with pytest.raises(ValueError):
        candidate.validate_scope(options, dict(review, policy_source=None if fork else {}), SHA)
    options.libero_products = tmp_path
    with pytest.raises(ValueError):
        candidate.validate_scope(options, review, SHA)
    options.role = OFT
    options.libero_products = None
    with pytest.raises(ValueError):
        candidate.validate_scope(options, dict(review, role=OFT, schema=candidate.oft.SCHEMA), SHA)


@pytest.mark.parametrize("role,adapter,field", [
    ("bench-robotwin", candidate.robotwin, "sdist_products"),
    ("policy-octo", candidate.octo, "octo_products"),
    ("bench-robodojo", candidate.robodojo, "robodojo_products"),
    ("policy-pi05-robodojo", candidate.robodojo, "robodojo_products"),
])
def test_offline_role_cannot_mix_products_or_reuse_a_different_review(monkeypatch, tmp_path, role, adapter, field):
    monkeypatch.setattr(candidate.build, "git", lambda *a: "")
    directory = tmp_path / "products"
    directory.mkdir()
    alias = tmp_path / "other"
    alias.symlink_to(directory)
    review = dict(source_commit=SHA, role=role, schema=adapter.SCHEMA, enrolled=False, built=False,
                  release_eligible=False, catalog_sha256="c" * 64, base_inputs_sha256="d" * 64)
    options = Namespace(role=role, source_receipt=None, base_inputs=tmp_path / "base", max_base_tar_bytes=10,
                        material_catalog=tmp_path / "catalog", scratch_free_bytes=37, **{field: directory})
    errors = [{field: None}, {field: alias}, {"source_receipt": alias}, {"openpi_products": directory}]
    faults = [dict(built=True), dict(release_eligible=True), dict(schema="other"), dict(enrolled=True)]
    if role == "bench-robotwin":
        options.compiler_archive = tmp_path / "gcc"
        options.compiler_archive.touch()
        options.cuda_directory = tmp_path / "cuda"
        options.cuda_directory.mkdir()
        review.update(double_build_checked=True, products_sha256="e" * 64, torch_cuda_arch_list="8.9", compiled=False)
        tail = (directory, "e" * 64, options.compiler_archive, options.cuda_directory, "8.9")
        errors.extend([{"compiler_archive": None}, {"cuda_directory": alias}, {"cuda_directory": None}])
        faults.extend([dict(double_build_checked=False), dict(compiled=True)])
    else:
        errors.extend([{"compiler_archive": alias}, {"cuda_directory": directory}])
        if role == "policy-octo":
            tail = (directory,)
        else:
            tail = (role, directory)
            review["upstream_dependencies_satisfied"] = False
            faults.append(dict(upstream_dependencies_satisfied=True))
    candidate.validate_scope(options, review, SHA)
    for fault in faults:
        with pytest.raises(ValueError):
            candidate.validate_scope(options, {**review, **fault}, SHA)
    for change in errors:
        with pytest.raises(ValueError):
            candidate.validate_scope(Namespace(**{**vars(options), **change}), review, SHA)

    def recheck(store, read, commit, reserve, base, limit, *args):
        assert (commit, reserve, base, limit) == (SHA, 37, (options.base_inputs, "d" * 64), 10)
        assert args == tail
        return review.copy()

    monkeypatch.setattr(candidate, "MaterialCatalog", lambda *args: Namespace(root=tmp_path))
    monkeypatch.setattr(adapter, "recipe", lambda read: dict(base_image="a", runtime_python_image="b"))
    monkeypatch.setattr(adapter, "review", recheck)
    monkeypatch.setattr(candidate.docker, "resolve_bindings", lambda *a: a)
    bindings, arguments = candidate.prepare(options, review, SHA, tmp_path)
    assert bindings == (options.base_inputs, "d" * 64, arguments, tmp_path)
    with pytest.raises(ValueError, match="Reassembled"):
        candidate.prepare(options, dict(review, extra=True), SHA, tmp_path)
