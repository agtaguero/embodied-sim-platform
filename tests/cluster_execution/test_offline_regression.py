"""Use real tiny offline materials, a detached source snapshot and a synthetic Docker engine."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess

import pytest

from scripts.dev import offline_regression as runner
from . import test_regression_materials as tiny

batch, materials = tiny.batch, tiny.materials
IMAGE = "sha256:" + "a" * 64
LAYERS = ["sha256:" + sha256(b"layer").hexdigest()]


@pytest.fixture
def scenario(materials, tmp_path, monkeypatch, isolated_engine_lock):
    m = materials
    m.output = tmp_path / "private"
    m.args = ["--inputs", str(m.order), m.pin, "--output", str(m.output), "--commit", m.commit,
              "--panda-repository", str(tmp_path / "panda"), "--maniskill-wheel", str(m.path),
              "--reserve-bytes", "0", "--peak-bytes", "1024", "--cache-limit-bytes", "4096"]
    m.tag, m.fault, m.commands, m.count = None, None, [], 0
    original = subprocess.run
    monkeypatch.setattr(runner.single.build, "ROOT", m.repo)
    monkeypatch.setattr(runner.os, "getuid", lambda: 1234)
    monkeypatch.setattr(runner.os, "getgid", lambda: 321)

    def assets(repo, wheel, output, *, catalog, panda_from_catalog):
        assert panda_from_catalog == (repo is None) == ("--panda-from-catalog" in m.args)
        manifest, checksum = catalog
        assert sha256(manifest.read_bytes()).hexdigest() == checksum
        (output / "fixtures").mkdir(parents=True)
        return dict(source_commit=m.commit if m.fault != "fixture" else "f" * 40)

    def snapshot(work):
        m.count += 1
        changed = m.fault == "drift" and m.count == 2 or m.fault == "concurrent" and m.count == 4
        return dict(builder="other" if m.fault == "builder" and m.count == 3 else "local",
                    cache_upper_bytes=4000 if m.fault == "cache" else 3000,
                    engine_free_bytes=2000 if m.fault == "free" else 8192, scratch_free_bytes=8192,
                    image_rows=1 + int(bool(m.tag)), same_filesystem=True, image_rows_sha256="b" if changed else "a")

    def inspect(name):
        if name.startswith(runner.REPOSITORY):
            if not m.tag:
                return None
            if m.fault == "replaced" and m.tested:
                return "sha256:" + "c" * 64, "linux/amd64", LAYERS
            return IMAGE, "linux/amd64", [] if m.fault == "parent" else LAYERS
        return m.image.config, "linux/amd64", LAYERS

    def docker(*args):
        if args[:2] == ("image", "ls"):
            assert args[-1] == runner.REPOSITORY
            return ["prior"] if m.fault == "previous" else []
        if args[:2] == ("image", "inspect"):
            assert args[-1] == IMAGE
            if "RepoTags" in args[3]:
                return [json.dumps([m.tag, "another:name"] if m.fault == "alias" else [m.tag])]
            return ["unexpected" if m.fault == "owner" else m.marker]
        if args[:2] == ("container", "ls"):
            assert args[-1] == "ancestor=" + IMAGE
            return ["running"] if m.fault == "in-use" else []
        assert args == ("image", "rm", "--no-prune", "--", m.tag)
        if m.fault != "stuck":
            m.tag = None
        return []

    def simulate(cmd, **kwargs):
        if cmd[0] != "docker":
            return original(cmd, **kwargs)
        m.commands.append(cmd)
        fd, = kwargs["pass_fds"]
        with runner.docker.engine_lock(fd):
            pass
        if cmd[1] == "buildx":
            assert "--network=none" in cmd and "--pull=false" in cmd and "--build-context" in cmd
            options = dict(cmd[i + 1].split("=", 1) for i, opt in enumerate(cmd) if opt == "--build-arg")
            assert options.get("REGRESSION_UID") == "1234" and options.get("REGRESSION_GID") == "321"
            assert (Path(cmd[-1]) / "wheels/foo-1-py3-none-any.whl").read_bytes() == b"wheel"
            m.tag = cmd[cmd.index("--tag") + 1]
            m.marker = cmd[cmd.index("--label") + 1].split("=")[1]
            Path(cmd[cmd.index("--iidfile") + 1]).write_text(IMAGE)
            return subprocess.CompletedProcess(cmd, 0)
        assert cmd[1] == "run" and "--init" in cmd[:cmd.index(IMAGE)]
        assert cmd[cmd.index("--user") + 1] == "1234:321"
        if "scripts.dev.regression_native" in cmd:
            mode = cmd[-1]
            assert cmd[-2] == "--mode" and "--reports-only" not in cmd
            assert "--network=none" in cmd and "--cap-drop=ALL" in cmd and "--read-only" in cmd
            assert not any("/service-inputs" in part or "--gpus" in part for part in cmd)
            assert any(part.startswith("SIM_PLATFORM_TEST_PANDA_ASSETS=/fixtures/") for part in cmd)
            volumes = [cmd[i + 1] for i, opt in enumerate(cmd) if opt == "--mount"]
            source = Path(volumes[0].split(",")[1][4:])
            out = m.output / "results/native"
            out.mkdir()
            if mode == "sources":
                assert volumes[0].endswith(",dst=/project,readonly")
                assert (source / ".runtimes/sources/test.py").read_bytes() == b"source"
                assert (source / ".local-data/vla-fixtures/input.npz").read_bytes() == b"fixture"
                names = sorted(runner.regression_native.SOURCES)
            else:
                assert mode == "mesa"
                names = sorted(runner.regression_native.MESA)
            (out / f"{mode}.log").write_text("native supplemental run")
            if m.fault == "duplicate":
                names[-1] = names[0]
            xml = "".join(f'<testcase classname="{c}" name="{n}"/>' for c, n in
                          (item.rsplit(".", 1) for item in names))
            (out / f"{mode}.xml").write_text(
                f'<testsuites><testsuite tests="{len(names)}" skipped="0" failures="0" errors="0">'
                + xml + "</testsuite></testsuites>")
            result = runner.regression_native.evidence(out, mode, m.commit, runner.suite._tree(source, m.commit))
            m.tested = True
            if m.fault == "tamper":
                (out / f"{mode}.log").write_text("different report")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(result).encode())
        if "scripts.dev.regression_services" in cmd:
            assert cmd[-2:] == ["--mode", "registry"] and "--reports-only" not in cmd
            assert "--network=none" in cmd and "--read-only" in cmd and "--cap-drop=ALL" in cmd
            volumes = [cmd[i + 1] for i, opt in enumerate(cmd) if opt == "--mount"]
            assert volumes[-1].endswith("/services,dst=/service-inputs,readonly")
            source = Path(volumes[0].split(",")[1][4:])
            out = m.output / "results/services"
            out.mkdir()
            (out / "registry.log").write_text("4 passed")
            (out / "registry.xml").write_text(
                '<testsuites><testsuite tests="4" skipped="0" failures="0" errors="0">'
                + "<testcase/>" * 4 + "</testsuite></testsuites>")
            record = runner.regression_services.evidence(out, "registry", m.commit, runner.suite._tree(source, m.commit))
            m.tested = True
            if m.fault == "tamper":
                (out / "registry.log").write_text("replaced report")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(record).encode())
        assert "--reports-only" in cmd[cmd.index(IMAGE):]
        assert "SIM_PLATFORM_TEST_EVALUATOR_ROOT=/fixtures/evaluators" in cmd
        assert {"--network=none", "--pull=never", "--read-only", "--cap-drop=ALL", "--rm",
                "--security-opt=no-new-privileges", "--entrypoint=/usr/bin/timeout"} <= set(cmd)
        assert cmd[cmd.index(IMAGE) + 1:cmd.index(IMAGE) + 3] == ["--kill-after=30s", "5400"]
        volumes = [cmd[i + 1] for i, opt in enumerate(cmd) if opt == "--mount"]
        destinations = ["/project,readonly", "/fixtures,readonly", "/results"]
        if m.fault == "include-tools":
            destinations.append("/software-tools,readonly")
            assert "SIM_PLATFORM_TEST_NGINX=/software-tools/bin/nginx" in cmd
            assert any(part.startswith("PATH=/software-tools/bin:") for part in cmd)
        assert [v.split(",dst=")[1] for v in volumes] == destinations
        source = Path(volumes[0].split(",")[1][4:])
        assert runner.suite._tree(source, m.commit, checkout=True)
        m.tested = True
        if m.fault == "timeout":
            raise subprocess.CalledProcessError(124, cmd)
        out = m.output / "results/suite"
        out.mkdir()
        (out / "pytest.log").write_text("1 passed")
        (out / "pytest.xml").write_text(
            '<testsuites><testsuite tests="1" skipped="0" failures="0" errors="0"><testcase/></testsuite></testsuites>')
        record = runner.suite._evidence(out, m.commit, runner.suite._tree(source, m.commit))
        pin = sha256(runner.suite.encode(record)).hexdigest()
        if m.fault == "tamper":
            (out / "pytest.xml").write_text("changed")
        if m.fault == "checkout":
            (m.repo / "modified").touch()
        if m.fault == "counts":
            record["passed"] = True
        if m.fault != "missing":
            record["receipt_sha256"] = "0" * 64 if m.fault == "pin" else pin
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(record).encode())

    m.tested = False
    monkeypatch.setattr(runner.regression_fixtures, "prepare", assets)
    monkeypatch.setattr(runner.inventory, "cache_snapshot", snapshot)
    monkeypatch.setattr(runner.inventory, "docker", docker)
    monkeypatch.setattr(runner.docker, "inspect_local", inspect)
    monkeypatch.setattr(runner.single.build, "offline_builder", lambda images, builder: None)
    monkeypatch.setattr(subprocess, "run", simulate)
    return m


@pytest.mark.parametrize("uid,gid,create", [(1000, 1000, []), (1234, 321, ["group", "user"]),
                                           (1000, 321, ["group"]), (1234, 100, ["user"])])
def test_regression_image_resolves_peer_account_without_replacing_existing_ids(uid, gid, create):
    recipe = Path(runner.__file__).with_name("Dockerfile.regression").read_text().replace("\\\n", " ")
    # Simulate the image after native_worker.sh. No external account utilities are available.
    shell = """
getent() { [ "$2" = 1000 ] || [ "$1:$2" = group:100 ]; }
groupadd() { echo "group $*"; }
useradd() { echo "user $*"; }
"""
    setup = "\n".join(line.removeprefix("RUN --network=none ") for line in recipe.splitlines() if "getent" in line)
    result = subprocess.run(["/bin/sh", "-ec", shell + setup], capture_output=True, check=True, text=True,
                            env=dict(PATH="/nonexistent", REGRESSION_UID=str(uid), REGRESSION_GID=str(gid)))
    commands = [line.split() for line in result.stdout.splitlines()]
    assert [cmd[0] for cmd in commands] == create
    for cmd in commands:
        assert cmd[cmd.index("-g") + 1] == str(gid)
        if cmd[0] == "user":
            assert cmd[cmd.index("-u") + 1] == str(uid)
    assert "ARG REGRESSION_UID=1000" in recipe and "ARG REGRESSION_GID=1000" in recipe
    assert "USER ${REGRESSION_UID}:${REGRESSION_GID}" in recipe
    assert "pwd.getpwuid(os.getuid())" in recipe


@pytest.mark.parametrize("fault", [None, "tamper", "in-use", "concurrent"])
def test_explicit_service_checks_never_issue_an_ordinary_gate(scenario, capsys, monkeypatch, fault):
    m = scenario
    m.fault = fault

    def stage(root, store, path, mode):
        assert mode == "registry"
        path.mkdir()
        return dict(mode=mode, files={"distribution.archive": "f" * 64})

    monkeypatch.setattr(runner.regression_service_inputs, "stage", stage)
    args = [*m.args, "--services-only", "registry"]
    if fault:
        with pytest.raises(SystemExit, match="2"):
            runner.main(args)
        assert m.tested and not (m.output / "service-checks.json").exists()
        assert not list(m.output.rglob("regression.json"))
        return
    runner.main(args)
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "registry" and result["passed"] == 4 and result["skipped"] == 0
    assert result["image_retired"] and not m.tag and result["test_network"] == "none"
    assert result.pop("service_checks_sha256") == runner.suite._digest(m.output / "service-checks.json")
    assert result == json.loads((m.output / "service-checks.json").read_bytes())
    assert not list(m.output.rglob("regression.json")) and not (m.output / "runner.json").exists()


@pytest.mark.parametrize("options", [["--memory-mib", "16385"], ["--cpus", "9"], []])
def test_service_kit_and_limits_are_required_before_build(scenario, options):
    m = scenario
    with pytest.raises(SystemExit, match="2"):
        runner.main([*m.args, "--services-only", "all", *options])
    assert not m.commands and not (m.output / "service-checks.json").exists()


@pytest.mark.parametrize("from_catalog", [False, True])
def test_software_gate_binds_outputs_and_retires_the_image(scenario, capsys, from_catalog):
    m = scenario
    if from_catalog:
        pos = m.args.index("--panda-repository")
        m.args[pos:pos + 2] = ["--panda-from-catalog"]
    runner.main(m.args)
    result = json.loads(capsys.readouterr().out)
    path = Path(result.pop("receipt"))
    assert path == m.output / "results/suite/regression.json"
    assert result.pop("runner_sha256") == runner.suite._digest(m.output / "runner.json")
    assert result == json.loads((m.output / "runner.json").read_bytes())
    assert result["image_retired"] and not result["deployed"] and not result["qualified"]
    assert result["inputs_sha256"] == runner.suite._digest(m.output / "inputs.json")
    assert runner.suite.verify(m.repo, m.commit, path, result["receipt_sha256"])["passed"] == 1
    assert len(m.commands) == 2 and m.tag is None
    assert not Path(m.commands[0][-1]).exists()
    with pytest.raises(SystemExit, match="2"):
        runner.main(m.args)
    assert len(m.commands) == 2


@pytest.mark.parametrize("fault", ["cache", "free", "previous", "fixture", "drift", "root", "root-group",
                                   "link", "store", "mount"])
def test_blockers_before_build(scenario, fault, tmp_path, monkeypatch):
    m = scenario
    m.fault = fault
    if fault == "root":
        monkeypatch.setattr(runner.os, "getuid", lambda: 0)
    if fault == "root-group":
        monkeypatch.setattr(runner.os, "getgid", lambda: 0)
    if fault == "link":
        (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)
        m.args.extend(["--output", str(tmp_path / "link" / "out")])
    if fault == "store":
        m.args.extend(["--output", str(m.root / "out")])
    if fault == "mount":
        m.args.extend(["--output", str(tmp_path / "out,readonly")])
    with pytest.raises(SystemExit, match="2"):
        runner.main(m.args)
    assert not m.commands and not (m.output / "runner.json").exists()
    assert not (m.root / "out").exists()


@pytest.mark.parametrize("fault", ["builder", "parent", "checkout", "timeout", "concurrent", "missing",
                                   "pin", "counts", "tamper", "stuck", "alias", "owner", "in-use", "replaced"])
def test_no_gate_after_failure_or_ambiguous_retirement(scenario, fault):
    m = scenario
    m.fault = fault
    with pytest.raises(SystemExit, match="2"):
        runner.main(m.args)
    assert (m.output / "build.json").is_file() and not (m.output / "runner.json").exists()
    assert not (m.output / "results/suite/regression.json").exists()
    assert bool(m.tag) == (fault in ("stuck", "alias", "owner", "in-use", "replaced"))
    assert m.tested == (fault not in ("parent", "builder"))


def test_cli_fixtures_are_explicit_read_only_and_excluded_from_service_probes(scenario, monkeypatch):
    m = scenario
    m.fault = "include-tools"
    prepared = []

    def stage(root, commit, inputs, output, reserve):
        assert root == m.repo and commit == m.commit and inputs == [str(m.order), m.pin]
        output.mkdir()
        prepared.append(output)
        return {"lock_sha256": "a" * 64}

    monkeypatch.setattr(runner.regression_tools, "stage", stage)
    with pytest.raises(SystemExit, match="2"):
        runner.main([*m.args, "--include-tools", "--services-only", "registry"])
    assert not prepared
    runner.main([*m.args, "--include-tools"])
    assert len(prepared) == 1 and not prepared[0].exists()
    assert json.loads((m.output / "inputs.json").read_bytes())["tools"]["lock_sha256"] == "a" * 64


@pytest.mark.parametrize("fault", [None, "duplicate", "tamper"])
def test_mesa_rechecks_exact_native_inputs_without_minting_the_software_gate(scenario, capsys, fault):
    m = scenario
    m.fault = fault
    args = [*m.args, "--native-only", "mesa"]
    if fault:
        with pytest.raises(SystemExit):
            runner.main(args)
        assert not (m.output / "native-checks.json").exists()
    else:
        runner.main(args)
        report = json.loads(capsys.readouterr().out)
        path = m.output / "native-checks.json"
        assert sha256(path.read_bytes()).hexdigest() == report["native_checks_sha256"]
        assert report["passed"] == 8 and report["skipped"] == 0 and report["mode"] == "mesa"
        assert not report["qualified"] and not report["deployed"] and report["image_retired"]
    assert any("scripts.dev.regression_native" in command for command in m.commands)
    assert m.tag is None and not list(m.output.rglob("regression.json"))
    assert not (m.output / "service-checks.json").exists()
    with pytest.raises(SystemExit):
        runner.main([*args, "--services-only", "all"])


@pytest.mark.parametrize("fault", [None, "tamper", "duplicate"])
def test_source_group_reads_only_staged_inputs_and_does_not_issue_a_gate(scenario, capsys, tmp_path, monkeypatch, fault):
    m = scenario
    m.fault = fault
    catalog = tmp_path / "inputs/manifests/source/catalog.json"
    fixture = tmp_path / "observation.npz"
    tasks = tmp_path / "libero"
    flags = ["--source-fixtures", str(catalog), "d" * 64, str(tasks), str(fixture)]

    def stage(root, commit, output, *, catalog, libero, fixture):
        assert root == m.repo and commit == m.commit
        assert (str(catalog[0]), catalog[1], str(libero), str(fixture)) == tuple(flags[1:])
        for path, data in ((".runtimes/sources/test.py", b"source"), (".local-data/vla-fixtures/input.npz", b"fixture")):
            target = output / path
            target.parent.mkdir(parents=True)
            target.write_bytes(data)
        return dict(source_commit=m.commit, files=2)

    monkeypatch.setattr(runner.regression_source_fixtures, "prepare", stage)
    for incomplete in (flags, ["--native-only", "sources"], ["--native-only", "mesa", *flags]):
        with pytest.raises(SystemExit):
            runner.main([*m.args, *incomplete])
        assert not m.output.exists()
    args = [*m.args, "--native-only", "sources", *flags]
    if fault:
        with pytest.raises(SystemExit):
            runner.main(args)
        assert not (m.output / "native-checks.json").exists()
    else:
        runner.main(args)
        result = json.loads(capsys.readouterr().out)
        inputs = m.output / "inputs.json"
        assert sha256(inputs.read_bytes()).hexdigest() == result["inputs_sha256"]
        assert json.loads(inputs.read_bytes())["native_sources"]["files"] == 2
        assert result["mode"] == "sources" and result["passed"] == 7 and not result["skipped"]
        assert not result["qualified"] and not result["deployed"] and result["image_retired"]
    assert m.tag is None and not list(m.output.rglob("regression.json"))
    assert not (m.repo / ".runtimes").exists() and not (m.repo / ".local-data").exists()


def test_mesa_rejects_missing_or_skipped_native_workflows(tmp_path):
    (tmp_path / "mesa.log").write_text("diagnostics")
    xml = tmp_path / "mesa.xml"
    for skipped in (0, 1):
        xml.write_text(f'<testsuites><testsuite tests="2" skipped="{skipped}" errors="0" failures="0">'
                       '<testcase name="partial"/><testcase name="second">'
                       + ("<skipped/>" if skipped else "") + '</testcase></testsuite></testsuites>')
        with pytest.raises(ValueError):
            runner.regression_native.evidence(tmp_path, "mesa", "a" * 40, "b" * 40)
