"""Committed inputs, per-image baselines and conservative update scope."""

import json
import shutil
import subprocess
import sys

import pytest

from scripts.dev import build_capability_image as build, plan_image_updates as updates
from scripts.dev import build_native_batch, release_inventory as inventory


def commit(repo, **files):
    for name, data in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    build.git(repo, "add", "--all")
    build.git(repo, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
              "-c", "commit.gpgSign=false", "commit", "-qm", "committed inputs")
    return build.git(repo, "rev-parse", "HEAD")


SDIST_USERS = {"policy-openpi", "policy-openpi-robocasa", "policy-pi05-robodojo",
               "bench-robodojo", "bench-robotwin", "policy-octo"}
ENROLLED = SDIST_USERS | {"bench-libero", "policy-openvla-oft", "bench-robocasa"}


def check_native_selection(result, consumers):
    assert not scope(result, "hold")
    assert scope(result) == consumers
    assert len(scope(result, "unchanged")) == 22 - len(consumers)


def test_native_batch_only_rechecks_roles_without_a_registered_recipe(repo, monkeypatch):
    monkeypatch.setattr(build, "ROOT", repo)
    assert not build_native_batch.candidate_roles(updates.revision(repo, "HEAD"))
    catalog = inventory.read(repo / updates.CATALOG)
    for role in ("bench-robotwin", "bench-robodojo"):
        catalog[role].pop("materials")
    initial = commit(repo, **{updates.CATALOG: json.dumps(catalog)})
    roles = build_native_batch.candidate_roles(initial)
    assert set(roles) == {"bench-robotwin", "bench-robodojo"}
    assert set(build_native_batch.selection(initial, roles, None).values()) == {"review"}
    assert set(build_native_batch.selection(initial, roles, initial).values()) == {"reuse"}
    revision = commit(repo, **{updates.IMAGES + "native_robotwin.py": "new image stage"})
    selection = build_native_batch.selection(revision, roles, initial)
    assert {k for k, action in selection.items() if action == "review"} == {"bench-robotwin"}
    with pytest.raises(subprocess.CalledProcessError):
        build_native_batch.selection(initial, roles, revision)


@pytest.fixture
def repo(tmp_path):
    build.git(tmp_path, "init", "--quiet", "--template=")
    catalog = inventory.read(inventory.CATALOG)
    files = {updates.CATALOG, updates.WORKSTATION, updates.CAPTURE}
    files.update(entry["materials"] for entry in catalog.values() if "materials" in entry)
    for name in files:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(build.ROOT / name, tmp_path / name)
    shutil.copytree(build.ROOT / updates.LOCKS, tmp_path / updates.LOCKS)
    commit(tmp_path)
    return tmp_path


def scope(result, action="build"):
    return {k for k, v in result["roles"].items() if v["action"] == action}


def test_initial_does_not_turn_vendor_or_overlay_images_into_automatic_builds(repo, capsys, monkeypatch):
    job = updates.plan(repo, "HEAD", initial=True)
    assert len(job["roles"]) == 22
    assert len(scope(job)) == 22 and not scope(job, "hold")
    assert not scope(job, "unchanged")
    assert {"control", "web", "worker-data", "bench-maniskill", "policy-maniskill-torch", "policy-groot"} <= scope(job)
    assert "bench-simpler" in scope(job)
    assert ENROLLED <= scope(job)
    for role in ("oidc-recovery", "postgres", "unknown"):
        with pytest.raises(ValueError, match="registered"):
            updates.plan(repo, "HEAD", initial=True, roles=[role])
    monkeypatch.setattr(build, "ROOT", repo)
    monkeypatch.setattr(sys, "argv", ["plan", "--initial", "--role", "control", "--role", "worker-data"])
    updates.main()
    assert scope(json.loads(capsys.readouterr().out)) == {"control", "worker-data"}


def test_historical_export_alias_and_multiple_digests_require_review(repo):
    catalog = inventory.read(repo / updates.CATALOG)
    catalog["worker-lerobot-export"]["target"] = "cpu-data"
    commit(repo, **{updates.CATALOG: json.dumps(catalog)})
    result = updates.plan(repo, "HEAD", initial=True, roles=["worker-lerobot-export"])
    assert scope(result, "hold") == {"worker-lerobot-export"}
    images = {"worker-data": "site/data@sha256:" + "1" * 64, "worker-data/warm": "site/data@sha256:" + "2" * 64}
    state = inventory.advance(None, {"revision": "r1", "images": images}, "none", catalog)
    result = updates.plan(repo, "HEAD", state=state)
    assert result["roles"]["worker-data"]["reason"] == "multiple-active-digests"
    assert scope(result, "hold") == {"worker-data"}


@pytest.mark.parametrize("path", [updates.IMAGES + "native_graphics.py", updates.IMAGES + "Dockerfile.native",
                                  updates.IMAGES + "install_native.py"])
def test_shared_native_inputs_select_registered_targets(repo, path):
    commit(repo, **{path: "changed"})
    expected = {name for name, recipe in inventory.read(repo / updates.CATALOG).items()
                if recipe.get("dockerfile") == updates.IMAGES + "Dockerfile.native"}
    if path.endswith("/install_native.py"):
        expected.add("worker-resource")
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == expected
    assert not scope(result, "hold")


def test_scope_uses_committed_blobs_and_both_sides_of_a_rename(repo):
    old = "local_platform/cluster_execution/executor.py"
    name = "apps/web/src/a file\nwith separators.ts"
    before = commit(repo, **{old: "logic"})
    (repo / name).parent.mkdir(parents=True)
    (repo / old).rename(repo / name)
    end = commit(repo)
    (repo / updates.CATALOG).write_text("not part of this commit")
    result = updates.plan(repo, end, base=before)
    assert scope(result) == {"control", "web"}
    assert result["roles"]["web"]["paths"] == [name]
    assert result["roles"]["control"]["paths"] == [old]
    assert not scope(result, "hold")
    assert not scope(updates.plan(repo, end, base=end))
    with pytest.raises(ValueError, match="unavailable locally"):
        updates.plan(repo, end, base="--help")


def test_download_and_remote_preview_handlers_rebuild_only_control(repo):
    paths = {"local_platform/" + key + ".py" for key in (
        "generation_control/api", "generation_control/export_download", "generation_control/retained",
        "generation_control/preview", "generation_control/preview_sources",
        "resource_files/api", "downloads", "data_assets/published",
    )}
    commit(repo, **{path: "HTTP" for path in paths})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == {"control"} and not scope(result, "hold")
    assert set(result["roles"]["control"]["paths"]) == paths


@pytest.mark.parametrize(("path", "expected"), [
    ("scripts/dev/pilot_image_checks.py", {"control", "worker-data"}),
    (updates.IMAGES + "check_web.sh", {"web"}),
    ("scripts/dev/check_export_image.py", {"worker-lerobot-export"}),
])
def test_build_probe_changes_select_only_consuming_targets(repo, path, expected):
    commit(repo, **{path: "check"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == expected
    assert not scope(result, "hold")


@pytest.mark.parametrize("module", ["native_checks", "artifact_store/api", "artifact_store/worker_api",
                                   "artifact_store/garbage"])
def test_control_only_native_checks_and_object_endpoints(repo, module):
    path = "local_platform/cluster_execution/" + module + ".py"
    commit(repo, **{path: "server implementation"})
    change = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(change) == {"control"} and not scope(change, "hold")
    assert change["roles"]["control"]["paths"] == [path]


def test_resource_gc_changes_rebuild_control_but_keep_worker_inspection_inputs(repo):
    collection = {"local_platform/resource_files/" + stem + ".py" for stem in ("gc", "gc_api", "object_cache")}
    commit(repo, **{path: "collector" for path in collection})
    change = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(change) == {"control"} and len(scope(change, "unchanged")) == 21
    assert set(change["roles"]["control"]["paths"]) == collection

    shared = {"local_platform/resource_files/inspect.py", "local_platform/resource_files/new_backend.py"}
    commit(repo, **{path: "shared" for path in shared})
    mixed = updates.plan(repo, "HEAD", base="HEAD^^")
    assert scope(mixed, "unchanged") == {"web"}
    assert len(scope(mixed)) == 21
    for role in scope(mixed):
        expected = shared | collection if role == "control" else shared
        assert set(mixed["roles"][role]["paths"]) == expected


def test_checkout_dockerignore_does_not_enter_the_archived_context(repo):
    commit(repo, **{".dockerignore": "local_platform/\napps/web/\n"})
    change = updates.plan(repo, "HEAD", base="HEAD^")
    assert len(scope(change, "unchanged")) == 22
    legacy = updates.plan(repo, "HEAD", base="HEAD^", roles=["policy-external-host"])
    assert scope(legacy, "hold") == {"policy-external-host"}
    commit(repo, **{".gitattributes": "local_platform/** export-ignore\n"})
    assert len(scope(updates.plan(repo, "HEAD", base="HEAD^"))) == 22


def test_cluster_admission_wiring_changes_only_controller(repo):
    wiring = {"local_platform/app/native_routing.py", "local_platform/cluster_execution/native_adapter.py",
              "local_platform/maniskill_execution/cluster.py"}
    commit(repo, **{p: "route" for p in wiring}, **{"local_platform/README.md": "architecture"})
    change = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(change) == {"control"} and not scope(change, "hold")
    assert set(change["roles"]["control"]["paths"]) == wiring


def test_history_queries_do_not_invalidate_execution_images(repo):
    changes = {"local_platform/runs/" + name + ".py" for name in ("api", "presentation", "live_episodes")}
    commit(repo, **{path: "archived display" for path in changes})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == {"control"} and not scope(result, "hold")
    assert set(result["roles"]["control"]["paths"]) == changes
    # A storage or worker format change still needs runtime validation.
    commit(repo, **{"local_platform/native/live_progress.py": "changed journal writer"})
    assert len(scope(updates.plan(repo, "HEAD", base="HEAD^"))) == 21


def test_serial_catalog_changes_leave_worker_model_validation_bound(repo):
    catalog = {"local_platform/models/serial_catalog.py", "local_platform/robotwin_serial/api.py",
               "local_platform/robocasa_serial/api.py"}
    commit(repo, **{path: "HTTP catalog change" for path in catalog})
    change = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(change) == {"control"} and not scope(change, "hold")
    assert set(change["roles"]["control"]["paths"]) == catalog
    for module in ("models/cluster_qualification", "models/control", "robotwin_execution/model_registry",
                   "robocasa_execution/model_registry", "robotwin_serial/service", "robocasa_serial/service"):
        commit(repo, **{"local_platform/" + module + ".py": "runtime validation change"})
        change = updates.plan(repo, "HEAD", base="HEAD^")
        assert len(scope(change)) == 21 and scope(change, "unchanged") == {"web"}


def test_split_import_and_controller_changes_keep_worker_digests(repo):
    # The API factory assembles these queues and publishers. The worker reads
    # their sealed requests through separate handlers and shared service code.
    first = build.git(repo, "rev-parse", "HEAD")
    folder = "local_platform/generation_control/"
    control = {folder + name + ".py" for name in (
        "import_requests", "capture_requests", "capture_controller", "plan_checks", "validation_requests", "releases",
    )}
    panel = "apps/web/src/features/data/DataImportPanel.tsx"
    commit(repo, **{path: "api" for path in control}, **{panel: "ui"})
    result = updates.plan(repo, "HEAD", base=first)
    assert scope(result) == {"control", "web"}
    assert set(result["roles"]["control"]["paths"]) == control
    assert result["roles"]["web"]["paths"] == [panel]
    assert len(scope(result, "unchanged")) == 20 and not scope(result, "hold")
    commit(repo, **{folder + "service.py": "shared", "local_platform/cluster_pod/dataset_transfer.py": "handler"})
    shared = updates.plan(repo, "HEAD", base=first)
    assert len(scope(shared)) == 22 and not scope(shared, "hold")


def test_freeze_is_control_only_but_shared_domain_access_remains_a_worker_input(repo):
    first = build.git(repo, "rev-parse", "HEAD")
    control = {"local_platform/persistence/freeze.py", "local_platform/migration/importer.py"}
    changed = commit(repo, **{p: "ownership" for p in control})
    result = updates.automatic_plan(repo, "HEAD", base=first)
    assert scope(result) == {"control"} and len(scope(result, "unchanged")) == 21
    assert set(result["roles"]["control"]["paths"]) == control and not scope(result, "hold")
    shared = "local_platform/persistence/domain.py"
    commit(repo, **{shared: "shared"})
    for base in (first, changed):
        result = updates.plan(repo, "HEAD", base=base)
        assert scope(result, "unchanged") == {"web"}
        assert all(row["paths"] == [shared] for role, row in result["roles"].items() if role not in {"web", "control"})


def test_worker_archive_keeps_image_tools_and_reports_without_host_clients(repo, tmp_path_factory):
    tools = {f"scripts/dev/{name}.py" for name in (
        "prepare_worker_wheels", "wheel_inputs", "pilot_image_checks", "check_export_image",
        "compact_uv_cache", "isolate_runtime_environments", "create_vla_fixture",
    )}
    retained = tools | {"scripts/lib/runtime_paths.sh", "scripts/validation/validate_libero_registry.py",
                        "scripts/validation/validate_generation_capability.py", "scripts/validation/future.py",
                        "docs/validation/validation-capture-capabilities.json", "docs/validation/history.json"}
    omitted = {"scripts/validation/validate_benchmark_http.py", "scripts/validation/validate_media_http.py",
               "scripts/validation/validate_robocasa_replay_groups.py",
               "scripts/validation/README.md", "scripts/dev/local_main_event.py", "scripts/dev/path [0].py",
               "docs/validation/log.md", "docs/validation/old/subdir/log.md"}
    first = commit(repo, **dict.fromkeys(retained, "stored"))
    head = commit(repo, **dict.fromkeys(omitted, "local"))
    changed = commit(repo, **dict.fromkeys(retained, "new values"))
    for revision in (first, head):
        context = tmp_path_factory.mktemp("archived")
        build.archive(repo, revision, ["scripts", "docs/validation"], context)
        assert {str(path.relative_to(context)) for path in context.rglob("*") if path.is_file()} == retained
        assert all((context / name).read_text() == "stored" for name in retained)
    result = updates.plan(repo, head, base=first)
    assert not result["deployment_paths"] and len(scope(result, "unchanged")) == 22
    live = updates.plan(repo, changed, base=head)
    assert scope(live, "unchanged") == {"web"}
    assert all("scripts/validation/future.py" in row["paths"] for role, row in live["roles"].items() if role != "web")


def test_host_builder_still_invalidates_its_roles_when_absent_from_image(repo, tmp_path_factory):
    root = commit(repo, **{"scripts/lib/runtime_paths.sh": "kept"})
    changed = commit(repo, **{"scripts/dev/build_capability_image.py": "new builder"})
    context = tmp_path_factory.mktemp("archived")
    build.archive(repo, changed, ["scripts"], context)
    assert not (context / "scripts/dev/build_capability_image.py").exists()
    assert not scope(updates.plan(repo, changed, base=root), "unchanged")


def test_replay_candidate_lock_is_host_only_and_does_not_enable_a_role(repo, tmp_path_factory):
    lock = "config/runtime-specs/robocasa/image-inputs/replay-linux-amd64-cp311.wheels.lock.txt"
    neighbor = lock.replace("replay-linux", "other-linux")
    base = commit(repo, **{neighbor: "retained", "scripts/lib/runtime_paths.sh": "runtime"})
    head = commit(repo, **{lock: "pinned", "scripts/dev/check_robocasa_replay_inputs.py": "review"})
    plan = updates.plan(repo, head, base=base)
    assert not plan["deployment_paths"] and len(scope(plan, "unchanged")) == 22
    for revision in (base, head):
        context = tmp_path_factory.mktemp("build-context")
        build.archive(repo, revision, ["config", "scripts"], context)
        assert not (context / lock).exists()
        assert (context / neighbor).read_text() == "retained"
        assert (context / "scripts/lib/runtime_paths.sh").read_text() == "runtime"
        assert not (context / "scripts/dev/check_robocasa_replay_inputs.py").exists()
    changed = commit(repo, **{neighbor: "unexpected"})
    assert scope(updates.plan(repo, changed, base=head), "unchanged") == {"web"}


def test_fresh_site_samples_are_absent_from_the_build_context_and_update_plan(repo, tmp_path_factory):
    prefix = "config/kubernetes/"
    examples = {prefix + x: "{}" for x in (
        "cluster.example.json", "workstation-cpu.example.json", "workstation-storage.example.json"
    )}
    active = {prefix + x: "keep" for x in (
        "workstation-cpu.json", "workstation-storage.json", "workstation-data.example.yaml",
        "storage.example.yaml", "another.example.json", "chart/values.yaml",
    )}
    base = commit(repo, **active)
    head = commit(repo, **examples)
    result = updates.plan(repo, head, base=base)
    assert not result["deployment_paths"] and len(scope(result, "unchanged")) == 22
    for target in (base, head):
        context = tmp_path_factory.mktemp("build-context")
        build.archive(repo, target, ["config"], context)
        assert not any((context / name).exists() for name in examples)
        assert all((context / name).read_text() == value for name, value in active.items())
        assert (context / updates.CATALOG).is_file()
    changed = commit(repo, **{name: "review" for name in active})
    assert updates.plan(repo, changed, base=head)["deployment_paths"] == sorted(active)


@pytest.mark.parametrize("name, consumers", [
    ("octo", {"policy-octo"}), ("openpi", {"policy-openpi", "policy-openpi-robocasa"}),
])
def test_retired_dockerfile_fragments_only_select_their_policies_on_deletion(repo, name, consumers):
    fragment = updates.IMAGES + name + ".dockerfile.inc"
    other = updates.IMAGES + "other.dockerfile.inc"
    base = commit(repo, **{fragment: "old build stage", other: "unknown"})
    (repo / fragment).unlink()
    removed = commit(repo)
    restored = commit(repo, **{fragment: "new content"})
    # Inspect the committed target even when the checkout already contains a newer file.
    plan = updates.plan(repo, removed, base=base)
    check_native_selection(plan, consumers)
    assert not plan["deployment_paths"]
    for previous in (base, removed):
        assert updates.plan(repo, restored, base=previous)["deployment_paths"] == [fragment]
    (repo / other).unlink()
    assert updates.plan(repo, commit(repo), base=restored)["deployment_paths"] == [other]


def test_chart_and_receipts_do_not_trigger_image_loops(repo):
    chart = "config/kubernetes/chart/values.yaml"
    actual = "config/kubernetes/cluster.json"
    commit(repo, **{actual: "{}", "config/kubernetes/cluster.example.json": "{}"})
    review = updates.plan(repo, "HEAD", base="HEAD^")
    assert review["deployment_paths"] == [actual]
    assert len(scope(review, "unchanged")) == 22
    commit(repo, **{chart: "new: true", "docs/guide.md": "notes", "tests/new.py": "test",
                    "scripts/dev/plan_image_updates.py": "tools", "apps/web/tests/smoke.test.cjs": "unit",
                    "contracts/README.md": "scope", "scripts/setup/README.md": "host",
                    "scripts/setup/reproduce.py": "host profiles",
                    updates.WORKSTATION: (repo / updates.WORKSTATION).read_text() + "\n"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert len(scope(result, "unchanged")) == 22
    assert result["deployment_paths"] == [chart]
    commit(repo, **{"config/version.json": "{}"})
    assert scope(updates.plan(repo, "HEAD", base="HEAD^")) == {"control", "web"}


@pytest.mark.parametrize("name", ["pinned-wheels.json", "linux-amd64-cp312-cu128.lock.txt"])
def test_groot_vendor_and_runtime_locks_change_only_the_policy(repo, name):
    commit(repo, **{updates.SPECS + "policy-groot17/" + name: "new"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == {"policy-groot"} and not scope(result, "hold")


def test_simpler_environment_lock_is_specific_to_the_simulator(repo):
    commit(repo, **{updates.SPECS + "simpler/linux-amd64-cp310.lock.txt": "changed"})
    job = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(job) == {"bench-simpler"}
    assert not scope(job, "hold")


def test_catalog_only_changes_one_role_and_removing_a_native_lock_is_tracked(repo):
    catalog = inventory.read(repo / updates.CATALOG)
    catalog["bench-libero"]["target"] = "new"
    commit(repo, **{updates.CATALOG: json.dumps(catalog)})
    changed = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(changed) == {"bench-libero"}
    assert not scope(changed, "hold")
    shared = updates.SPECS + "maniskill/debian-bookworm-amd64.lock.json"
    commit(repo, **{shared: "shared"})
    consumers = {"bench-maniskill", "policy-maniskill-torch", "gen-maniskill",
                 "replay-libero-cpu", "gen-robocasa-mimicgen", "policy-groot", "bench-simpler"} | ENROLLED
    plan = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(plan) == consumers
    assert not scope(plan, "hold")
    (repo / shared).unlink()
    commit(repo)
    plan = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(plan) == consumers
    assert not scope(plan, "hold")
    descriptor = inventory.read(repo / updates.CAPTURE)
    for key, expected in [
        ("system_packages", {"worker-mujoco", "worker-resource"}),
        ("runtimes", {"worker-mujoco"}),
    ]:
        entry = descriptor[key] if key == "system_packages" else descriptor[key][0]
        commit(repo, **{updates.SPECS + "capture-mujoco/" + entry["lock"]: "changed"})
        assert scope(updates.plan(repo, "HEAD", base="HEAD^")) == expected


def test_compare_effective_requirement_groups_instead_of_installing_them(repo):
    local = updates.LOCKS + "local.lock.txt"
    for name, extra in [("pytest", set()), ("ruff", set()), ("mujoco", {"worker-resource"}),
                        ("h5py", {"worker-resource", "worker-data", "control", "worker-lerobot-export"})]:
        text = (repo / local).read_text()
        assert text.count("\n" + name + "==") == 1
        commit(repo, **{local: text.replace("\n" + name + "==", "\n" + name + "==0.")})
        result = updates.plan(repo, "HEAD", base="HEAD^")
        native = {role for role, row in inventory.read(repo / updates.CATALOG).items() if "materials" in row}
        assert scope(result) == (extra | native if name in {"mujoco", "h5py"} else set())
        assert not scope(result, "hold")
    export = updates.LOCKS + "lerobot-export.lock.txt"
    content = (repo / export).read_text()
    commit(repo, **{export: content.replace("==", "==0.", 1)})
    assert scope(updates.plan(repo, "HEAD", base="HEAD^")) == {"worker-lerobot-export"}


@pytest.mark.parametrize("module", ["image_materials", "offline_oci", "offline_docker"])
def test_material_reader_change_rechecks_all_supported_builds(repo, module):
    commit(repo, **{f"scripts/dev/{module}.py": "new staging policy"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert not scope(result, "unchanged")
    assert scope(result) == scope(updates.plan(repo, "HEAD", initial=True))


@pytest.mark.parametrize("module", ["prepare_worker_wheels", "wheel_inputs"])
def test_wheel_stage_rebuilds_all_python_roles(repo, module):
    commit(repo, **{f"scripts/dev/{module}.py": "changed wheel handling"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == scope(updates.plan(repo, "HEAD", initial=True)) - {"web"}
    assert not scope(result, "hold")


@pytest.mark.parametrize("path", [updates.LIBERO_INPUTS, "scripts/dev/check_libero_materials.py",
                                  "scripts/dev/libero_recipe.py", updates.SPECS + "libero/image-inputs/evaluation.json",
                                  "scripts/dev/check_libero_products.py", "scripts/dev/libero_products.py",
                                  updates.SPECS + "libero/image-inputs/evaluation-products.lock.json",
                                  "scripts/dev/build_libero_products.py", "scripts/dev/libero_wheel_worker.py",
                                  "scripts/dev/libero_candidate.py",
                                  updates.IMAGES + "native_libero.py"])
def test_evaluation_raw_lock_rebuilds_consumers_without_touching_replay(repo, path):
    commit(repo, **{path: "new origin hashes"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    shared = set()
    if path in {"scripts/dev/build_libero_products.py", "scripts/dev/libero_wheel_worker.py",
                "scripts/dev/check_libero_products.py", "scripts/dev/libero_products.py"}:
        shared |= SDIST_USERS
    check_native_selection(result, shared | {"bench-libero"})


@pytest.mark.parametrize("path", ["scripts/dev/libero_abi.py", "scripts/dev/libero_toolchain.py",
                                  updates.SPECS + "libero/image-inputs/egl-toolchain.lock.json"])
def test_shared_compiler_and_elf_checks_follow_the_locked_products(repo, path):
    from scripts.dev import sdist_products

    base = updates.revision(repo, "HEAD")
    catalog = inventory.read(repo / updates.CATALOG)
    images, products = {}, {}
    for index, role in enumerate(sorted(ENROLLED)):
        item = catalog[role]
        descriptor = build.ROOT / item["materials"]
        runtime, = inventory.read(descriptor)["runtimes"]
        pins = build.locked_wheel_requirements(build.recipe_lock(descriptor, runtime["lock"]))
        products[role] = {line for line in pins if line.partition("==")[0] in sdist_products.EXTENSIONS}
        images[role] = {"source": f"site/{role}@sha256:{index:064x}", "source_commit": base,
                        "recipe": item["dockerfile"] + "#" + item["target"]}
    # The OpenPI policies reuse the RoboDojo evdev wheel. RoboCasa uses a different build.
    compiled = set().union(*(products[role] for role in sdist_products.ROLES))
    consumers = {"bench-libero"} | {role for role, pins in products.items() if pins & compiled}
    state = inventory.advance(None, {"revision": "r1", "images": images}, "none", catalog)
    target = commit(repo, **{path: "changed"})
    check_native_selection(updates.plan(repo, target, base=base), consumers)
    assert scope(updates.automatic_plan(repo, target, state=state)) == consumers


@pytest.mark.parametrize("path", [updates.OPENPI_INPUTS, updates.OPENPI_BUILD_TOOLS, updates.OPENPI_LEROBOT,
                                  "scripts/dev/check_openpi_materials.py", "scripts/dev/openpi_lerobot.py",
                                  "scripts/dev/ingest_openpi_source.py", "scripts/dev/ingest_openpi_tools.py",
                                  "scripts/dev/build_openpi_lerobot.py", "scripts/dev/openpi_wheel_worker.py",
                                  "config/runtime-specs/policy-pi05/openpi-native.json",
                                  "config/runtime-specs/policy-pi05/openpi-products.lock.json",
                                  "scripts/dev/openpi_candidate.py", "scripts/dev/openpi_products.py",
                                  updates.IMAGES + "native_openpi.py", "scripts/dev/openpi_recipe.py", ".sim-platform-root",
                                  updates.SPECS + "policy-pi05/editable-backend.lock.txt"])
def test_openpi_selection_includes_robodojo_only_for_its_build_tools(repo, path):
    commit(repo, **{path: "shared"})
    plan = updates.plan(repo, "HEAD", base="HEAD^")
    consumers = {"policy-openpi", "policy-openpi-robocasa"}
    if path in {updates.OPENPI_BUILD_TOOLS, "scripts/dev/check_openpi_materials.py", "scripts/dev/openpi_recipe.py",
                updates.SPECS + "policy-pi05/editable-backend.lock.txt"}:
        consumers.add("policy-pi05-robodojo")
    check_native_selection(plan, consumers)


@pytest.mark.parametrize("file", ["scripts/dev/build_candidate_sdists.py", "scripts/dev/sdist_products.py",
                                  "scripts/dev/sdist_worker.py", "config/requirements/candidate-sdist-builder.lock.txt"])
def test_source_tool_review_only_reaches_consumers(repo, file):
    commit(repo, **{file: "changed"})
    plan = updates.plan(repo, "HEAD", base="HEAD^")
    targets = {"bench-robotwin"}
    if file.endswith(".py"):
        targets |= {"policy-octo", "bench-robodojo", "policy-pi05-robodojo", "policy-openpi", "policy-openpi-robocasa"}
    check_native_selection(plan, targets)


@pytest.mark.parametrize("file", [updates.ROBODOJO_SOURCES, "scripts/dev/robodojo_sources.py",
                                  "scripts/dev/robodojo_candidate.py", "scripts/dev/robodojo_recipe.py",
                                  updates.IMAGES + "native_robodojo.py",
                                  updates.SPECS + "robodojo/image-inputs/candidate.json"])
def test_robodojo_source_locks_review_both_consumers_and_no_other_roles(repo, file):
    commit(repo, **{file: "revised projection"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    check_native_selection(result, {"bench-robodojo", "policy-pi05-robodojo"})


@pytest.mark.parametrize("file,roles", [
    ("scripts/dev/openpi_sources.py", {"bench-robocasa", "policy-openpi", "policy-openpi-robocasa"}),
    ("scripts/dev/openpi_workspace.py", {"policy-pi05-robodojo", "policy-openpi", "policy-openpi-robocasa"}),
    ("scripts/dev/check_candidate_sources.py",
     set(updates.EVALUATION_SOURCES) | {"bench-robodojo", "policy-pi05-robodojo"}),
    ("scripts/dev/evaluation_sources.py", set(updates.EVALUATION_SOURCES)),
    ("scripts/dev/native_candidate_context.py", set()),
    ("scripts/dev/maniskill_physics.py", {"gen-maniskill", "bench-maniskill", "policy-maniskill-torch"}),
    ("scripts/dev/check_oft_inputs.py", {"policy-openvla-oft"}),
    ("scripts/dev/check_robocasa_inputs.py", {"bench-robocasa", "policy-openpi-robocasa"}),
    ("scripts/dev/robocasa_image.py", {"bench-robocasa", "policy-openpi-robocasa"}),
    (updates.SPECS + "policy-pi05-robocasa/image-fork.lock.json", {"bench-robocasa", "policy-openpi-robocasa"}),
    ("scripts/dev/robocasa_recipe.py", {"bench-robocasa"}),
    ("scripts/dev/probe_robocasa_candidate.py", {"bench-robocasa"}),
    ("scripts/dev/build_native_candidate.py", set()),
    ("scripts/dev/build_native_batch.py", set()),
    ("scripts/dev/store_candidate_products.py", set()),
    (updates.IMAGES + "native_oft.py", {"policy-openvla-oft"}),
    (updates.IMAGES + "native_robocasa.py", {"bench-robocasa"}),
    (updates.SPECS + "robocasa/image-inputs/evaluation.json", {"bench-robocasa"}),
    ("scripts/dev/check_robotwin_inputs.py", {"bench-robotwin"}),
    ("scripts/dev/stage_robotwin.py", {"bench-robotwin"}),
    (updates.SPECS + "robotwin/image-inputs/evaluation-products.lock.json", {"bench-robotwin"}),
    (updates.SPECS + "robodojo/image-inputs/evaluation-review.lock.json", {"bench-robodojo"}),
    (updates.SPECS + "policy-robodojo-pi05/image-inputs/policy-review.lock.json", {"policy-pi05-robodojo"}),
    ("scripts/dev/robotwin_candidate.py", {"bench-robotwin"}),
    ("scripts/dev/robotwin_toolchain.py", {"bench-robotwin"}),
    (updates.IMAGES + "native_robotwin.py", {"bench-robotwin"}),
    (updates.SPECS + "robotwin/image-inputs/evaluation.json", {"bench-robotwin"}),
    (updates.SPECS + "robotwin/image-inputs/curobo-v0.7.8.ref", {"bench-robotwin"}),
    (updates.SPECS + "robodojo/image-inputs/evaluation-products.lock.json", {"bench-robodojo"}),
    (updates.SPECS + "robodojo/image-inputs/kit-extensions.lock.json", {"control", "bench-robodojo"}),
    (updates.SPECS + "robodojo/image-inputs/camera-materials.lock.json", {"control", "bench-robodojo"}),
    ("scripts/dev/prepare_robodojo_kit.py", {"bench-robodojo"}),
    (updates.SPECS + "policy-robodojo-pi05/image-inputs/policy-products.lock.json", {"policy-pi05-robodojo"}),
    ("scripts/dev/octo_candidate.py", {"policy-octo"}),
    (updates.IMAGES + "native_octo.py", {"policy-octo"}),
    (updates.IMAGES + "native_worker.sh", {"policy-octo", "policy-pi05-robodojo"}),
    (updates.SPECS + "policy-octo/image-inputs/candidate.json", {"policy-octo"}),
    ("scripts/setup/cuda_build.py", {"bench-robotwin"}),
    (updates.IMAGES + "Dockerfile.vla", set()),
    (updates.SPECS + "libero/evaluation-linux-amd64-cp310-cpu.lock.txt", {"bench-libero"}),
    (updates.SPECS + "robotwin/image-inputs/source.json", {"bench-robotwin"}),
    (updates.SPECS + "robocasa/image-inputs/source.json", {"bench-robocasa"}),
    *((path, {role}) for role, path in updates.EVALUATION_SOURCES.items()),
])
def test_evaluation_projection_changes_only_select_their_consumers(repo, file, roles):
    commit(repo, **{file: "updated source contract"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    check_native_selection(result, roles)


@pytest.mark.parametrize("role,paths", sorted(updates.WHEEL_INPUTS.items()))
def test_new_wheel_and_archive_locks_select_only_their_owner(repo, role, paths):
    commit(repo, **{path: "new pins" for path in paths})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    check_native_selection(result, {role})
    assert len(scope(result, "unchanged")) == 21


def test_lock_sources_are_excluded_by_exact_path_and_octo_selects_its_policy(repo, tmp_path_factory):
    direct = "config/runtime-specs/policy-groot17/requirements.in"
    neighbor = "config/requirements/future.in"
    shared = "config/runtime-specs/policy-octo/requirements.lock"
    site = "config/kubernetes/k3d/host-storage.mount.in"
    kept = {path: "runtime" for path in (direct, neighbor, shared, site)}
    host = {path: "draft" for path in build.HOST_LOCK_SOURCES if path != build.OCTO_REQUIREMENTS}
    first = commit(repo, **kept)
    second = commit(repo, **host)
    assert len(scope(updates.plan(repo, second, base=first), "unchanged")) == 22
    octo = commit(repo, **{build.OCTO_REQUIREMENTS: "jax[cuda12_pip]==0.4.20"})
    job = updates.plan(repo, octo, base=second)
    check_native_selection(job, {"policy-octo"})
    assert len(scope(job, "unchanged")) == 21 and not job["deployment_paths"]
    for revision in (first, second, octo):
        context = tmp_path_factory.mktemp("lock-inputs")
        build.archive(repo, revision, ["config"], context)
        assert all(not (context / name).exists() for name in build.HOST_LOCK_SOURCES)
        assert all((context / name).read_text() == data for name, data in kept.items())
    for path in (direct, neighbor, shared):
        changed = commit(repo, **{path: "changed"})
        assert scope(updates.plan(repo, changed, base="HEAD^"), "unchanged") == {"web"}


@pytest.mark.parametrize("role", sorted(ENROLLED))
def test_registered_recipe_changes_rebuild_only_the_changed_role(repo, role):
    name = inventory.read(repo / updates.CATALOG)[role]["materials"]
    spec = inventory.read(repo / name)
    spec["runtimes"][0]["imports"].append("logging")
    commit(repo, **{name: json.dumps(spec)})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == {role} and not scope(result, "hold")
    assert result["roles"][role]["paths"] == [name]


def test_offline_launcher_change_only_rechecks_unregistered_candidates(repo):
    launcher = "scripts/dev/run_candidate_tool.py"
    included = "scripts/dev/wheel_inputs.py"
    commit(repo, **{included: "image helper"})
    commit(repo, **{launcher: "host only"})
    check_native_selection(updates.plan(repo, "HEAD", base="HEAD^"), set())

    catalog = inventory.read(repo / updates.CATALOG)
    catalog["bench-robotwin"].pop("materials")
    initial = commit(repo, **{updates.CATALOG: json.dumps(catalog)})
    commit(repo, **{launcher: "host tool changed", updates.IMAGES + "native_octo.py": "new runtime"})
    result = updates.plan(repo, "HEAD", base=initial)
    assert scope(result, "hold") == {"bench-robotwin"}
    assert scope(result) == {"policy-octo"}
    build.archive(repo, "HEAD", ["scripts"], repo / "image")
    assert (repo / "image" / included).read_text() == "image helper"
    assert not (repo / "image" / launcher).exists()


@pytest.mark.parametrize("checker", ["material_targets", "check_candidate_wheels"])
def test_common_python_target_review_covers_both_openpi_and_candidate_inputs(repo, checker):
    commit(repo, **{"scripts/dev/" + checker + ".py": "marker change"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    check_native_selection(result, set(updates.WHEEL_INPUTS) | updates.OPENPI_ROLES | {"bench-libero"})


def test_bootstrap_tool_change_rebuilds_groot_and_keeps_unclassified_recipes_in_review(repo):
    path = "scripts/setup/bootstrap_tools.py"
    commit(repo, **{path: "bootstrap revision"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    check_native_selection(result, {"policy-groot"})
    assert result["roles"]["policy-groot"]["paths"] == [path]
    catalog = inventory.read(repo / updates.CATALOG)
    catalog["bench-robotwin"].pop("materials")
    base = commit(repo, **{updates.CATALOG: json.dumps(catalog)})
    commit(repo, **{path: "another bootstrap revision"})
    fallback = updates.plan(repo, "HEAD", base=base)
    assert scope(fallback) == {"policy-groot"}
    assert scope(fallback, "hold") == {"bench-robotwin"}


def test_shared_and_dynamic_worker_sources_are_not_control_only(repo):
    from local_platform.cluster_pod.handlers import source_files
    from local_platform.native.source_identity import with_execution_dependencies

    worker = set(source_files(build.ROOT))
    # The input sidecar, paired peers and prewarming can start outside the dynamic registry.
    worker.update(with_execution_dependencies(build.ROOT, [
        "local_platform/asset_inspection/service.py",  # Imported by the resource image smoke check.
        "local_platform/cluster_execution/artifact_store/worker_io.py", "local_platform/cluster_execution/worker.py",
        "local_platform/cluster_execution/paired_peer.py", "local_platform/cluster_execution/robodojo_peer.py",
        "local_platform/cluster_pod/prewarm_policy.py", "local_platform/robocasa_execution/paired.py",
        "local_platform/libero_execution/paired.py", "local_platform/maniskill_execution/paired.py",
        "local_platform/maniskill_execution/paired_policy.py", "local_platform/maniskill_execution/paired_visual_policy.py",
    ]))
    assert not {path for path in worker if updates.control_only(path)}
    shared = {"local_platform/cluster_execution/artifact_store/domain_files.py",
              "local_platform/generation_control/download_sources.py", "local_platform/generation_control/service.py"}
    assert shared <= worker and "scripts/setup/bootstrap_tools.py" not in worker
    files = shared | {"local_platform/cluster_execution/artifact_store/worker_io.py",
             "local_platform/cluster_execution/configuration.py",
             "docs/validation/validation-capture-capabilities.json", "scripts/validation/validate_libero_registry.py",
             "contracts/policy.proto", "scripts/lib/runtime_paths.sh", "scripts/setup/new_input.py",
             "local_platform/future.py", "local_platform/data_assets/episode_preview.py"}
    commit(repo, **{p: "shared" for p in files})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result, "unchanged") == {"web"}
    assert all(set(row["paths"]) == files for role, row in result["roles"].items() if role != "web")


def test_partial_promotions_missing_commits_and_paired_profiles(repo, monkeypatch):
    control = "local_platform/app/orchestrator.py"
    first = build.git(repo, "rev-parse", "HEAD")
    second = commit(repo, **{control: "orchestration"})
    third = commit(repo, **{updates.SPECS + "maniskill/linux-amd64-cp312-cu128.lock.txt": "new"})
    catalog = inventory.read(repo / updates.CATALOG)
    images = {}
    for i, (role, base) in enumerate({
        "control": second, "web": first, "worker-resource": "a" * 40,
        "worker-data": None, "bench-maniskill": third, "policy-maniskill-torch": first,
    }.items()):
        item = catalog[role]
        recipe = item["dockerfile"] + ("#" + item["target"] if "target" in item else "")
        row = images[role] = {"recipe": recipe, "source": "example/" + role + "@sha256:" + str(i) * 64}
        if base:
            row["source_commit"] = base
    state = inventory.advance(None, {"revision": "r3", "images": images}, "none", catalog)

    def pinned(name):
        return "registry/sim-platform/" + name + "@" + images[name]["source"].partition("@")[2]

    profile = {"id": "paired", "image": pinned("bench-maniskill"),
               "topology": {"policy_image": pinned("policy-maniskill-torch")}}
    values = {"images": {"control": pinned("control")}, "clusterConfiguration": {"profiles": [profile]}}
    original = subprocess.check_output

    def local_only(command, **kw):
        assert command[0] == "git" and "fetch" not in command
        assert kw["env"]["GIT_ALLOW_PROTOCOL"] == "" and kw["env"]["GIT_NO_LAZY_FETCH"] == "1"
        return original(command, **kw)

    monkeypatch.setattr(subprocess, "check_output", local_only)
    job = updates.plan(repo, third, state=state, values=values)
    assert scope(job) == {"worker-data", "worker-resource", "policy-maniskill-torch"}
    assert job["roles"]["worker-resource"]["unavailable_base"] == "a" * 40
    assert job["roles"]["worker-data"]["reason"] == "unknown-build-commit"
    assert job["review_bindings"] == ["profile/paired/policy_image"]
    assert "worker-lerobot-export" in scope(updates.plan(repo, third, state=state, roles=["worker-lerobot-export"]))
    profile["image"] += "0"
    with pytest.raises(ValueError, match="stale"):
        updates.plan(repo, third, state=state, values=values)


def test_recorded_main_bindings_are_bound_to_each_legacy_consumer_and_revision(repo):
    from copy import deepcopy

    from scripts.dev import image_promotion, release_site

    roles = ["control", "web", "bench-maniskill", "policy-maniskill-torch"]
    sources = {role: f"workstation/{role}@sha256:" + str(i) * 64 for i, role in enumerate(roles)}
    state = inventory.advance(None, {"revision": "r5", "images": sources}, "none", inventory.read(repo / updates.CATALOG))
    site = {"formal": {"pull": "new:5000"}}
    values = {
        "images": {role: release_site.pin("new:5000", role, sources[role].partition("@")[2]) for role in roles[:2]},
        "clusterConfiguration": {"profiles": [
            {"id": "pair", "image": "old:5000/" + sources[roles[2]],
             "topology": {"policy_image": "old:5000/" + sources[roles[3]]}},
        ]},
    }
    values["releaseImageBindings"] = release_site.image_bindings(values)
    legacy = image_promotion.legacy_bindings(site, state, values, "old:5000")
    observed = {"revision": "r5", "legacyBindings": legacy,
                "imageBindingsDigest": release_site.bindings_digest("r5", release_site.image_overlay(values))}
    original = deepcopy(values)

    def check(selected, saved=observed, settings=site):
        return updates.plan(repo, "HEAD", state=state, values=values, roles=selected,
                            site=settings, observed=saved)["review_bindings"]

    assert check(roles[2:]) == ["profile/pair", "profile/pair/policy_image"]
    assert check(roles[3:]) == ["profile/pair/policy_image"]
    assert check(["web"]) == ["images/web"]
    assert values == original
    with pytest.raises(ValueError, match="stale"):
        check(roles, None)
    with pytest.raises(ValueError, match="site"):
        check(roles, settings=None)
    with pytest.raises(ValueError, match="revision"):
        check(roles, {**observed, "revision": "r4"})
    with pytest.raises(ValueError, match="bindings"):
        check(roles, {**observed, "imageBindingsDigest": "sha256:" + "0" * 64})
    with pytest.raises(ValueError, match="legacy"):
        check(roles, {**observed, "legacyBindings": {"profile/pair": {}}})
    moved = deepcopy(observed)
    moved["legacyBindings"]["profile/new"] = moved["legacyBindings"].pop("profile/pair")
    with pytest.raises(ValueError, match="legacy"):
        check(roles, moved)
    changed = deepcopy(observed)
    changed["legacyBindings"]["profile/pair"]["canonical"] = values["images"]["control"]
    with pytest.raises(ValueError):
        check(roles, changed)
    # Even a self-consistent overlay cannot substitute another original source.
    profile = values["clusterConfiguration"]["profiles"][0]
    profile["image"] = profile["image"].replace("workstation/", "other/")
    values["releaseImageBindings"] = release_site.image_bindings(values)
    revised = deepcopy(observed)
    revised["imageBindingsDigest"] = release_site.bindings_digest("r5", release_site.image_overlay(values))
    revised["legacyBindings"]["profile/pair"]["legacy"] = profile["image"]
    with pytest.raises(ValueError, match="legacy"):
        check(roles, revised)


def test_auxiliary_profiles_staging_and_independent_containers_share_the_same_change_plan(repo):
    from copy import deepcopy

    catalog = inventory.read(repo / updates.CATALOG)
    roles = ["control", "web", "worker-resource", "worker-mujoco", "worker-data"]
    digest = "sha256:" + "a" * 64
    images = {role: "build/" + role + "@" + digest for role in roles}
    state = inventory.advance(None, {"revision": "r3", "images": images}, "none", catalog)
    pins = {role: "registry:5000/sim-platform/" + role + "@" + digest for role in roles}
    base = {"images": {role: pins[role] for role in ("control", "web")}, "clusterConfiguration": {"profiles": []}}
    secondary = deepcopy(base)
    secondary["clusterConfiguration"] = {
        "input_staging_images": {"probe": pins["worker-resource"]},
        "profiles": [{"id": "pair", "image": pins["worker-mujoco"],
                      "topology": {"simulator_image": pins["worker-resource"]}}]}
    release, workload = "0/lab/capture", "0/lab/Deployment/download/containers/server"
    values = {**base, "releaseHelmValues": {release: secondary}, "releaseWorkloadImages": {workload: pins["worker-data"]}}
    site = {"formal": {"pull": "registry:5000"}, "consumers": [["kubectl"]],
            "releaseHelm": [{"cluster": 0, "namespace": "lab", "release": "capture", "helm": ["helm"], "chart": "/chart"}],
            "releaseWorkloads": [{"cluster": 0, "namespace": "lab", "name": "download", "kind": "Deployment",
                "container": "server", "group": "containers", "role": "worker-data"}]}

    def check(selected, entries=values, settings=site):
        return updates.plan(repo, "HEAD", state=state, roles=selected, values=entries, site=settings)["review_bindings"]

    assert check(roles[2:]) == ["helm/0/lab/capture/profile/pair", "helm/0/lab/capture/profile/pair/simulator_image",
                               "helm/0/lab/capture/staging/probe", "workload/" + workload]
    assert check(["control"]) == ["helm/0/lab/capture/images/control", "images/control"]
    assert check(["worker-data"], settings=None) == ["workload/" + workload]
    assert check(["worker-mujoco"]) == ["helm/0/lab/capture/profile/pair"]
    with pytest.raises(ValueError, match="requires.*values"):
        updates.plan(repo, "HEAD", state=state, site=site)
    with pytest.raises(ValueError, match="unregistered"):
        check(["control"], settings={**site, "releaseHelm": []})
    with pytest.raises(ValueError, match="bindings differ"):
        check(["control"], {**values, "releaseWorkloadImages": {workload: pins["worker-resource"]}})
    bad = deepcopy(values)
    bad["releaseHelmValues"][release]["images"]["control"] = pins["web"]
    with pytest.raises(ValueError, match="images/control"):
        check(["worker-data"], bad, settings=None)
    with pytest.raises(ValueError, match="releaseImageBindings"):
        check(["worker-data"], {**values, "releaseImageBindings": {"images/web": pins["control"]}})
    for field, target in (("releaseHelmValues", release), ("releaseWorkloadImages", workload)):
        bad = deepcopy(values)
        if field == "releaseHelmValues":
            bad[field][target]["clusterConfiguration"]["profiles"][0]["topology"]["simulator_image"] += "0"
        else:
            bad[field][target] += "0"
        with pytest.raises(ValueError, match="stale"):
            check(["web"], bad, settings=None)


@pytest.mark.parametrize("path,roles", [
    ("config/runtime-specs/robocasa/mimicgen-build-sdists.json", {"gen-robocasa-mimicgen"}),
    ("config/runtime-specs/libero/generation-build-sdists.json", {"replay-libero-cpu"}),
    ("config/runtime-specs/libero/generation-linux-amd64-cp310-cpu.lock.txt", {"replay-libero-cpu"}),
    ("config/requirements/native-builder.lock.txt", {"gen-robocasa-mimicgen", "replay-libero-cpu"}),
    ("scripts/dev/prepare_mimicgen_sdists.py", {"gen-robocasa-mimicgen", "replay-libero-cpu"}),
])
def test_source_build_changes_only_select_the_consuming_native_roles(repo, path, roles):
    commit(repo, **{path: "changed"})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    if "replay-libero-cpu" in roles:
        roles = roles | {"bench-libero"}
    consumers = SDIST_USERS if path == "config/requirements/native-builder.lock.txt" else set()
    check_native_selection(result, roles | consumers)


def test_mimicgen_lock_consumers_follow_real_recipe_reads_but_task_stays_shared(repo):
    role = "gen-robocasa-mimicgen"
    descriptor = inventory.read(repo / updates.CATALOG)[role]["materials"]
    runtime, = inventory.read(repo / descriptor)["runtimes"]
    inputs = {}

    def read(name):
        inputs[name] = (build.ROOT / name).read_bytes()
        return inputs[name]

    lines = build.locked_wheel_requirements(read(updates.native_lock_path(descriptor, runtime)))
    build.mimicgen_inputs(read, runtime, lines)
    task = "config/generation/robocasa-mimicgen-tasks/OpenFridgeDrawer.json"
    assert set(inputs) == updates.MIMICGEN_LOCKS | {task}
    commit(repo, **{name: inputs[name].decode() for name in inputs if name != task})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == {role} and not scope(result, "hold")
    assert set(result["roles"][role]["paths"]) == updates.MIMICGEN_LOCKS
    assert not scope(updates.plan(repo, "HEAD", base="HEAD^", roles=["control", "replay-libero-cpu"]))

    commit(repo, **{task: inputs[task].decode()})
    shared = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(shared, "unchanged") == {"web"}
    assert {"control", "bench-libero"} <= scope(shared)


def test_removing_compatibility_still_tracks_locks_in_previous_recipe(repo):
    role = "gen-robocasa-mimicgen"
    descriptor = inventory.read(repo / updates.CATALOG)[role]["materials"]
    spec = inventory.read(repo / descriptor)
    del spec["runtimes"][0]["compatibility"]
    previous = updates.SPECS + "robocasa/mimicgen-packages.lock"
    commit(repo, **{previous: "old"})
    (repo / previous).unlink()
    commit(repo, **{descriptor: json.dumps(spec)})
    result = updates.plan(repo, "HEAD", base="HEAD^")
    assert scope(result) == {role} and not scope(result, "hold")
    assert set(result["roles"][role]["paths"]) == {descriptor, previous}
