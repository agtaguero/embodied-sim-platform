"""Real Git snapshots, offline locks and staged receipts with a synthetic local Docker engine."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.dev import catalog_chain, regression_roles as roles, regression_roles_runner as runner
from . import test_check_offline_build as tiny, test_local_build_budget as engine
from .test_ingest_image_materials import wheel_bytes
from .test_plan_image_updates import commit


batch, stage = tiny.batch, tiny.stage
single = roles.single
EXPORT = "worker-lerobot-export"
CID = "f" * 64


def xml(nodes, skipped=0):
    cases = []
    for index, node in enumerate(nodes):
        path, name = node.split("::")
        cls = path[:-3].replace("/", ".")
        body = "<skipped/>" if index < skipped else ""
        cases.append(f'<testcase classname="{cls}" name="{name}">{body}</testcase>')
    return (f'<testsuites><testsuite tests="{len(nodes)}" errors="0" failures="0" skipped="{skipped}">'
            + "".join(cases) + "</testsuite></testsuites>").encode()


def make_test_store(materials, root, tag):
    """The second transfer shares the inputs pin but has no business image layers."""
    order = root / materials.order.relative_to(materials.root)
    initial = root / materials.catalog.relative_to(materials.root)
    tiny.save(order, materials.order.read_bytes())
    tiny.save(initial, materials.catalog.read_bytes())
    catalog = json.loads(initial.read_bytes())
    lines = []
    for name in sorted(roles.WHEELS):
        data = wheel_bytes(tag, name.encode())
        digest = sha256(data).hexdigest()
        path = f"blobs/sha256/{digest[:2]}/{digest}"
        tiny.save(root / path, data)
        catalog["objects"][digest] = dict(path=path, bytes=len(data))
        filename = name.replace("-", "_") + "-1-py3-none-any.whl"
        catalog["items"][name] = dict(kind="wheel", state="cached", filename=filename,
                                      blob_sha256=digest, expected_sha256=digest)
        lines.append(f"{name}==1 --hash=sha256:{digest}\n")
    extension = tiny.extend(initial, items=catalog["items"], objects=catalog["objects"])
    manifest = root / "test-chain.json"
    checksum = tiny.save(manifest, catalog_chain.encode(materials.pin, [extension]))
    return order, manifest, checksum, "".join(lines)


@pytest.fixture
def role_case(stage, tmp_path, monkeypatch, isolated_engine_lock, capsys, request):
    m = stage
    m.output = tmp_path / "run"
    m.test_root = tmp_path / "test-store"
    order, chain, checksum, lock = make_test_store(m, m.test_root, getattr(request, "param", "py3-none-any"))
    updates = single.updates
    catalog = json.loads((m.repo / updates.CATALOG).read_bytes())
    catalog[EXPORT] = dict(catalog["worker-data"], target="cpu-export")
    line = f"foo==1 --hash=sha256:{m.path.name}\n"
    m.commit = commit(m.repo, **{
        updates.CATALOG: json.dumps(catalog), updates.LOCKS + "lerobot-export.lock.txt": line,
        updates.LOCKS + "postgres.lock.txt": line, updates.LOCKS + "artifacts.lock.txt": lock,
        roles.RUNNER: Path(runner.__file__).read_text(), ".gitignore": ".venv/\n.env\n",
        ".sim-platform-root": "root", "pytest.ini": "[pytest]", "tests/sample.py": "locked",
    })
    tiny.save(m.repo / "tests/.venv/bin/python", b"private")
    (m.repo / "tests/.env").write_text("private")
    tiny.cli(m, monkeypatch, capsys, *m.args, "--role", EXPORT, "--local-bases", "--export-python-image", m.image.ref)
    staged = m.dest / (EXPORT + ".json")
    record = json.loads(staged.read_bytes())
    m.tag = single.expected_tag(m.repo, record)
    m.receipt = dict(single.staged_inputs(record), schema="sim-platform-local-image.v1",
                     local_id=engine.IDENT, local_tag=m.tag)
    m.args = ["--commit", m.commit, "--role", EXPORT, "--output", str(m.output),
              "--inputs", str(m.order), m.pin, "--staged", str(staged), roles.suite._digest(staged),
              "--existing", *engine.write(tmp_path / "receipt.json", m.receipt),
              "--test-inputs", str(order), m.pin, "--test-catalog-chain", str(chain), checksum]
    m.fault, m.runs = "", []
    synthetic_engine(m, monkeypatch)
    return m


def synthetic_engine(m, monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///tmp/synthetic.sock")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "private")
    monkeypatch.setattr(roles.os, "getuid", lambda: 1234)
    monkeypatch.setattr(roles.os, "getgid", lambda: 2345)
    original = subprocess.run

    def inspect(tag):
        if tag == m.tag:
            value = engine.OTHER if m.fault == "replaced" and m.runs else engine.IDENT
        else:
            assert tag == single.docker.local_tag(m.image.record["manifest"])
            value = m.image.config
        return value, "linux/amd64", ["sha256:" + "f" * 64]

    def docker(*args):
        assert args == ("container", "ls", "-aq", "--no-trunc", "--filter", "id=" + CID)
        return [CID] if m.fault == "retained" else []

    def execute(cmd, **kwargs):
        if cmd[0] == "git":
            return original(cmd, **kwargs)
        assert cmd[:2] == ["docker", "run"]
        m.runs.append(cmd)
        with single.engine_lock(*kwargs["pass_fds"]):
            pass
        assert kwargs["check"] and kwargs["timeout"] == 1290 and kwargs["stdin"] == subprocess.DEVNULL
        env = kwargs["env"]
        assert set(env) == {"DOCKER_HOST", "DOCKER_CONFIG", "PATH", "HOME"}
        assert env["DOCKER_HOST"] == "unix:///tmp/synthetic.sock" and not list(Path(env["DOCKER_CONFIG"]).iterdir())
        assert {"--rm", "--init", "--network=none", "--cap-drop=ALL", "--read-only", "--pull=never",
                "--security-opt=no-new-privileges", "--entrypoint=/usr/bin/timeout", "1234:2345",
                "CUDA_VISIBLE_DEVICES=", "NVIDIA_VISIBLE_DEVICES=void", "--pids-limit=512"} <= set(cmd)
        assert cmd[cmd.index("--cpus") + 1] == "4"
        assert cmd[cmd.index("--memory") + 1] == cmd[cmd.index("--memory-swap") + 1] == "12288m"
        assert cmd[cmd.index("--tmpfs") + 1] == "/tmp:rw,exec,nosuid,nodev,size=6291456k"
        assert not set(cmd) & {"--gpus", "--privileged", "-p", "--publish", "--env-file", "-v"}
        assert cmd[cmd.index(engine.IDENT) + 1:-1] == [
            "--kill-after=30s", "1200", runner.PLATFORM, "-I", "-B", "/runner.py", EXPORT, "4"]
        mounts = [cmd[i + 1].split(",") for i, flag in enumerate(cmd) if flag == "--mount"]
        assert all(kind == "type=bind" and flag == "readonly" for kind, _, _, flag in mounts)
        files = {dst[4:]: Path(src[4:]) for _, src, dst, _ in mounts}
        assert set(files) == {"/kit", "/runner.py", "/app/tests", "/app/.sim-platform-root", "/app/pytest.ini"}
        assert all(p.is_relative_to(m.output) for p in files.values())
        assert list(files["/app/tests"].iterdir()) == [files["/app/tests"] / "sample.py"]
        assert roles.suite._digest(files["/kit"] / "requirements.txt") == cmd[-1]
        assert len(list(files["/kit"].glob("*.whl"))) == 8
        Path(cmd[cmd.index("--cidfile") + 1]).write_text(CID)
        kwargs["stderr"].write(b"pytest log")
        kwargs["stdout"].write(xml(runner.TESTS[EXPORT], int(m.fault == "skipped")))
        if m.fault == "timeout":
            raise subprocess.CalledProcessError(124, cmd)
        if m.fault == "dirty-after":
            (m.repo / "untracked").touch()
        return subprocess.CompletedProcess(cmd, 0)

    state = engine.inventory({m.tag: engine.IDENT}, revision=m.commit)
    monkeypatch.setattr(single.inventory, "snapshot", lambda: state)
    monkeypatch.setattr(single.inventory, "docker", docker)
    monkeypatch.setattr(single.docker, "inspect_local", inspect)
    monkeypatch.setattr(subprocess, "run", execute)


def test_existing_role_private_evidence_without_build_or_software_gate(role_case, capsys):
    m = role_case
    assert roles.main(m.args) == 0
    result = json.loads(capsys.readouterr().out)
    report = m.output / "role-checks.json"
    assert result.pop("role_checks_sha256") == roles.suite._digest(report)
    assert result == json.loads(report.read_bytes())
    assert result["source_commit"] == m.commit and result["source_tree"] == roles.suite._tree(m.repo, m.commit)
    assert result["catalog_sha256"] == result["test_catalog_chain"][0] != result["test_catalog_chain"][-1]
    assert result["role"] == EXPORT and result["local_id"] == engine.IDENT and result["local_tag"] == m.tag
    assert result["passed"] == 9 and not result["skipped"] and len(result["wheels"]) == 8
    assert not result["qualified"] and not result["published"] and not result["deployed"]
    assert result["reports"] == {n: roles.suite._digest(m.output / n) for n in ("pytest.xml", "pytest.log")}
    assert {p.name for p in m.output.iterdir()} == {"pytest.xml", "pytest.log", "role-checks.json"}
    assert roles.main(m.args) == 2 and len(m.runs) == 1
    with pytest.raises(SystemExit, match="2"):
        roles.parse_args([*m.args, "--role", "bench-libero"])


@pytest.mark.parametrize("role_case", ["cp310-cp310-linux_x86_64"], indirect=True)
def test_renamed_platform_wheels_do_not_become_pure_wheels(role_case):
    m = role_case
    with single.serial(m.output.parent) as fd, pytest.raises(ValueError, match="Wheel tags"):
        roles.run_locked(m.repo, roles.parse_args(m.args), engine_fd=fd)
    assert not m.runs


@pytest.mark.parametrize("fault", [
    "dirty", "role", "stage", "check", "pending", "pin", "test-chain", "test-inputs", "wheel", "store",
    "remote", "budget", "mount", "timeout", "skipped", "dirty-after", "retained", "replaced",
])
def test_no_result_on_ambiguous_inputs_or_incomplete_run(role_case, fault, monkeypatch, tmp_path):
    m = role_case
    m.fault = fault
    args = roles.parse_args(m.args)
    if fault == "dirty":
        (m.repo / "tests/sample.py").write_text("modified")
    if fault == "role":
        args.role = "bench-libero"
    if fault == "stage":
        stage = dict(single.pinned(*args.staged), dockerfile_sha256="9" * 64)
        args.staged = engine.write(tmp_path / "staged.json", stage)
    if fault == "check":
        args.existing = engine.write(tmp_path / "other.json", dict(m.receipt, build_check={}))
    if fault == "pending":
        folder = tmp_path / (single.inventory.PENDING + "other")
        folder.mkdir()
        args.existing = engine.write(folder / "copy", m.receipt)
    if fault == "pin":
        args.existing[1] = "0" * 64
    if fault == "test-chain":
        args.test_catalog_chain[0][1] = "0" * 64
    if fault == "test-inputs":
        args.test_inputs[1] = "0" * 64
    if fault == "wheel":
        wheel = next((m.test_root / "blobs/sha256").glob("*/*"))
        wheel.write_bytes(b"x" * wheel.stat().st_size)
    if fault == "store":
        args.output = m.test_root / "result"
    if fault == "remote":
        monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid")
    if fault == "budget":
        args.timeout_seconds = 0
    if fault == "mount":
        args.output = tmp_path / "run,readonly"
    with single.serial(tmp_path) as fd:
        with pytest.raises((ValueError, subprocess.CalledProcessError)):
            roles.run_locked(m.repo, args, engine_fd=fd)
    assert bool(m.runs) == (fault in {"timeout", "skipped", "dirty-after", "replaced", "retained"})
    assert not (args.output / "role-checks.json").exists()
    assert not list(m.output.rglob("regression.json"))


@pytest.mark.parametrize("role,total", [(EXPORT, 9), ("bench-libero", 2), ("gen-maniskill", 1)])
def test_runner_interpreters_no_host_environment_and_exact_readback(role, total, tmp_path, monkeypatch, capsysbinary):
    commands = []
    monkeypatch.setattr(runner, "_isolated", lambda: None)
    monkeypatch.setattr(runner, "LOCK", tmp_path / "requirements.txt")
    monkeypatch.setattr(runner, "REPORT", tmp_path / "pytest.xml")
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k other")
    pin = tiny.save(runner.LOCK, b"lock")

    def execute(cmd, *, env, check, stdout):
        assert check and stdout == sys.stderr and "PYTEST_ADDOPTS" not in env
        assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1" and env["SIM_PLATFORM_DATA"] == "/tmp/data"
        commands.append(cmd)
        if "pytest" in cmd:
            assert env["PYTHONPATH"] == "/tmp/testlib:/app"
            runner.REPORT.write_bytes(xml(cmd[-total:]))

    monkeypatch.setattr(subprocess, "run", execute)
    with pytest.raises(ValueError, match="pytest lock"):
        runner.run(role, "2", "0" * 64)
    assert not commands
    runner.run(role, "2", pin)
    assert capsysbinary.readouterr().out == runner.REPORT.read_bytes()
    assert {"--no-index", "--require-hashes", "--target=/tmp/testlib", "--no-deps"} <= set(commands[0])
    assert commands[-1][0] == (runner.LIBERO if role == "bench-libero" else runner.PLATFORM)
    assert ("--noconftest" in commands[-1]) == (role == "bench-libero")
    if role == EXPORT:
        assert commands[1] == (runner.READER, "-B", "-m", "local_platform.generation.lerobot_export", "--check-runtime")
    else:
        assert len(commands) == 2
    (tmp_path / "pytest.log").write_text("checks")
    assert roles._reports(tmp_path, role)["passed"] == total
    nodes = list(runner.TESTS[role])
    for bad in (nodes[:-1], nodes + nodes[:1], nodes[1:] + nodes[-1:], nodes[:-1] + ["other.py::extra"]):
        if bad != nodes:
            runner.REPORT.write_bytes(xml(bad))
            with pytest.raises(ValueError):
                roles._reports(tmp_path, role)
