"""Exercise service input isolation and private evidence without running any external binary."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile

import pytest

from scripts.dev import regression_checks, regression_service_inputs as inputs, regression_services as services


def test_select_pinned_service_blobs_only(tmp_path):
    root = tmp_path / "project"
    lock = root / inputs.LOCK
    lock.parent.mkdir(parents=True)
    data = b"unit-test archive"
    digest = sha256(data).hexdigest()
    path = tmp_path / "blobs/sha256" / digest[:2] / digest
    path.parent.mkdir(parents=True)
    spec = dict(archive_sha256=digest, archive_bytes=len(data))
    lock.write_text(json.dumps(dict(schema="sim-platform-regression-services.v1", platform="linux/amd64",
                                    services=dict(distribution=spec))))
    with pytest.raises(ValueError, match="Missing"):
        inputs.stage(root, tmp_path, tmp_path / "missing", "registry")
    path.write_bytes(data.upper())
    with pytest.raises(ValueError, match="Digest mismatch"):
        inputs.stage(root, tmp_path, tmp_path / "changed", "registry")
    path.write_bytes(data)
    from scripts.dev.build_capability_image import git
    from .test_plan_image_updates import commit

    git(root, "init", "--quiet", "--template=")
    path = "config/kubernetes/images/Dockerfile.platform"
    historical = "FROM scratch AS control\n"
    revision = commit(root, **{path: historical, "excluded": "not in the service kit"})
    catalog = "config/kubernetes/images/catalog.json"
    recipe = dict(recipeRevision=revision, dockerfile=path,
                  dockerfileSha256=sha256(historical.encode()).hexdigest())
    commit(root, **{path: "FROM scratch AS other\n", catalog: json.dumps({"oidc-recovery": recipe})})
    stage = tmp_path / "staged"
    record = inputs.stage(root, tmp_path, stage, "registry")
    assert record["files"] == {"distribution.archive": digest}
    assert {p.read_bytes() for p in stage.iterdir()} == {data, historical.encode()}
    assert record["archive_recipe"]["commit"] == revision
    (root / catalog).write_text(json.dumps({"oidc-recovery": dict(recipe, dockerfileSha256="0" * 64)}))
    with pytest.raises(ValueError, match="registered Dockerfile"):
        inputs.stage(root, tmp_path, tmp_path / "bad-recipe", "registry")
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="Missing or invalid"):
        inputs.stage(root, link, tmp_path / "linked", "registry")


def test_registry_fixture_only_replaces_missing_git_objects(tmp_path):
    from scripts.dev.build_capability_image import git
    from .test_plan_image_updates import commit

    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "--quiet", "--template=")
    path = "config/kubernetes/images/Dockerfile.platform"
    revision = commit(root, **{path: "original"})
    recipe = dict(recipeRevision=revision, dockerfile=path, dockerfileSha256=sha256(b"original").hexdigest())
    store = tmp_path / "store"
    fixture = store / "regression/recipes" / revision / path
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(b"other")
    # The local file would match this substituted pin. The Git blob must win.
    with pytest.raises(ValueError, match="registered Dockerfile"):
        inputs.archived_recipe(root, store, dict(recipe, dockerfileSha256=sha256(b"other").hexdigest()))
    fixture.with_suffix(".absent").write_bytes(b"original")
    with pytest.raises(ValueError, match="path in Git"):
        inputs.archived_recipe(root, store, dict(recipe, dockerfile=path.replace(".platform", ".absent")))

    # A partial clone may have the commit and tree but lack this specific blob.
    oid = git(root, "rev-parse", revision + ":" + path)
    (root / ".git/objects" / oid[:2] / oid[2:]).unlink()
    fixture.write_bytes(b"original")
    assert inputs.archived_recipe(root, store, recipe)[1] == b"original"
    for change in (dict(recipeRevision="1" * 40), dict(dockerfile=path + "/../other")):
        with pytest.raises(ValueError, match="invalid archived Dockerfile|Invalid archive recipe"):
            inputs.archived_recipe(root, store, dict(recipe, **change))
    with fixture.open("wb") as dst:
        dst.truncate(inputs.RECIPE_LIMIT + 1)
    with pytest.raises(ValueError, match="invalid archived Dockerfile"):
        inputs.archived_recipe(root, store, recipe)
    fixture.write_bytes(b"original")
    fixture.symlink_to(fixture.rename(tmp_path / "outside"))
    with pytest.raises(ValueError, match="invalid archived Dockerfile"):
        inputs.archived_recipe(root, store, recipe)


def test_selected_assets_follow_image_catalog():
    root = Path(__file__).resolve().parents[2]
    _, roles = inputs._pins(root, "all")
    catalog = json.loads((root / "config/kubernetes/images/catalog.json").read_bytes())
    assert set(roles) == {"postgres", "seaweedfs", "distribution"}
    for name in ("postgres", "seaweedfs"):
        assert "sha256:" + roles[name]["index_sha256"] == catalog[name]["digest"]
    assert inputs._target("postgres", "usr/share/postgresql/postgresql.conf.sample", {}) == (
        inputs.PG_SHARE + "postgresql.conf.sample")
    assert inputs._target("postgres", inputs.PG_SHARE + "postgresql.conf.sample", {}) is None
    assert inputs._target("postgres", inputs.PG_BIN + "pg_ctl", {})
    assert inputs._target("postgres", inputs.PG_BIN + "unreviewed", {}) is None


def test_service_allowlist_never_extracts_links_paths_or_duplicates(tmp_path):
    buf = BytesIO()
    with tarfile.open(mode="w", fileobj=buf) as files:
        for name in ["../registry", "/registry", "registry", "registry"]:
            files.addfile(tarfile.TarInfo(name))
        link = tarfile.TarInfo("usr/bin/weed")
        link.type = tarfile.SYMTYPE
        link.linkname = "/live"
        files.addfile(link)
        files.addfile(tarfile.TarInfo(inputs.PG_SHARE + "../other"))
    buf.seek(0)
    with tarfile.open(mode="r:", fileobj=buf) as files:
        selected = {}
        inputs._select(files, "seaweedfs", {}, selected)
        assert not selected
        for role in ("postgres", "distribution"):
            with pytest.raises(ValueError, match="Unsafe or duplicate"):
                inputs._select(files, role, {}, {})
    with pytest.raises(ValueError, match="selection"):
        inputs._write_selection(tmp_path, {"registry": b"changed"}, "a" * 64)
    assert not list(tmp_path.iterdir())


def _restart():
    return dict(postgres_marker=1729, versions=2, missing_status=404, remaining_databases=0, storage_rechecked=True,
                previous_start_us=100, postgres_start_us=200, independent_reader=True, probe_sha256="a" * 64)


@pytest.mark.parametrize("fault", ["missing", "skipped", "counts", "restart", "failure", "same-process",
                                   "reader", "guard", "pin", "unexpected"])
def test_partial_supplements_are_rejected(tmp_path, fault):
    _recovery_report(tmp_path)
    for name in services.groups("all"):
        if name == "recovery":
            continue
        count = 4 if name == "registry" and fault != "counts" else 2
        skipped = int(fault == "skipped")
        case = "<testcase><skipped/></testcase>" if skipped else "<testcase/>"
        failed = int(fault == "failure")
        xml = (f'<testsuites><testsuite tests="{count}" skipped="{skipped}" failures="{failed}" errors="0">'
               + "<testcase/>" * (count - 1) + case + "</testsuite></testsuites>")
        (tmp_path / f"{name}.xml").write_text(xml)
        if name != "s3" or fault != "missing":
            (tmp_path / f"{name}.log").write_text("test")
    restart = _restart()
    restart.update({"restart": dict(remaining_databases=1), "same-process": dict(postgres_start_us=100),
                    "reader": dict(independent_reader=False), "guard": dict(storage_rechecked=False),
                    "pin": dict(probe_sha256=""),
                    "unexpected": dict(other="extra")}.get(fault, {}))
    (tmp_path / "restart.json").write_text(json.dumps(restart))
    with pytest.raises(ValueError):
        services.evidence(tmp_path, "all", "c" * 40, "d" * 40)


def _recovery_report(tmp_path, *, case="test_joint_recovery_without_primary", revisions="6"):
    (tmp_path / "recovery.xml").write_text(
        '<testsuites><testsuite tests="1" skipped="0" failures="0" errors="0">'
        f'<properties><property name="independent_revisions" value="{revisions}" /></properties>'
        f'<testcase name="{case}" /></testsuite></testsuites>')
    (tmp_path / "recovery.log").write_text("private readback")


def test_isolated_store_recovery_is_pinned_and_required(tmp_path):
    assert services.groups("persistence")["recovery"] == [
        "tests/control_plane/isolated_object_recovery.py::test_joint_recovery_without_primary"]
    assert "recovery" not in services.groups("registry")
    assert services.groups("persistence")["postgres"] == ["-m", "postgres", "tests"]
    for name in ("postgres", "s3"):
        (tmp_path / f"{name}.xml").write_text(
            '<testsuites><testsuite tests="1" skipped="0" failures="0" errors="0"><testcase/></testsuite></testsuites>')
        (tmp_path / f"{name}.log").write_text("passed")
    restart = _restart()
    (tmp_path / "restart.json").write_text(json.dumps(restart))

    def collect():
        return services.evidence(tmp_path, "persistence", "a" * 40, "b" * 40)

    for invalid in (dict(case="test_read_same_store"), dict(revisions="1"), dict(revisions=""), dict(revisions="3.5")):
        _recovery_report(tmp_path, **invalid)
        with pytest.raises(ValueError, match="recovery"):
            collect()
    _recovery_report(tmp_path)
    report = collect()
    assert report["passed"] == 3 and report["groups"]["recovery"]["independent_revisions"] == 6
    assert not report["qualified"] and not report["deployed"]


def test_disposable_snapshot_does_not_follow_links_or_share_data(tmp_path):
    from tests.control_plane.isolated_object_recovery import _copy_store

    source, copy = tmp_path / "source", tmp_path / "copy"
    source.mkdir()
    with pytest.raises(ValueError, match="size"):
        _copy_store(source, copy)
    bad = source / "linked"
    bad.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="regular"):
        _copy_store(source, copy)
    assert not copy.exists()
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "entry").write_bytes(b"version")
    _copy_store(clean, copy)
    (copy / "entry").write_bytes(b"other")
    assert (clean / "entry").read_bytes() == b"version"
    with pytest.raises(FileExistsError):
        _copy_store(clean, copy)


def test_service_runner_ignores_live_connection_settings(monkeypatch):
    for name in ("PGHOST", "DATABASE_URL", "AWS_REGION", "DOCKER_HOST", "SIM_PLATFORM_TEST_POSTGRES_CREDENTIAL_FILE",
                 "SIM_PLATFORM_TEST_ARTIFACT_CREDENTIAL_FILE", "KUBECONFIG"):
        monkeypatch.setenv(name, "must-not-propagate")
    for name in ("SIM_PLATFORM_TEST_PANDA_ASSETS", "SIM_PLATFORM_TEST_MANISKILL_RUNTIME_ROOT",
                 "SIM_PLATFORM_TEST_EVALUATOR_ROOT", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        monkeypatch.setenv(name, "test")
    assert "must-not-propagate" not in regression_checks.environment().values()


def test_initialization_uses_the_staged_database_tools(tmp_path, monkeypatch):
    from scripts.dev import regression_persistence as db

    class StopBeforeLaunch(Exception):
        pass

    def intercept(command, *, env, **kwargs):
        assert command[0] == tmp_path / inputs.PG_BIN / "initdb"
        assert Path(command[command.index("-L") + 1]) == tmp_path / inputs.PG_SHARE
        assert command[command.index("-D") + 1] == tmp_path / "db"
        assert Path(env["PGHOST"]) == tmp_path / "socket"
        assert env["PG_SHAREDIR"] == command[command.index("-L") + 1]
        assert "--auth-local=peer" in command
        raise StopBeforeLaunch

    monkeypatch.setattr(db.subprocess, "run", intercept)
    with pytest.raises(StopBeforeLaunch), db.persistence(tmp_path):
        pytest.fail("Unexpected database launch")
