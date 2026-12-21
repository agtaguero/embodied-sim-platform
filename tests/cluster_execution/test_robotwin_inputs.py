"""RoboTwin candidate checks use isolated Git objects and inert package declarations."""

from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import check_robotwin_inputs as audit


@pytest.fixture
def sparse(tmp_path):
    git = audit.build.git
    donor = tmp_path / "donor"
    donor.mkdir()
    git(donor, "init", "--quiet", "--template=")
    (donor / "setup.py").write_text("raise RuntimeError('never run setup')\n")
    git(donor, "add", "setup.py")
    git(donor, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "input")
    git(donor, "tag", "v1.2.3")
    commit = git(donor, "rev-parse", "HEAD")
    ref = tmp_path / "capture"
    ref.write_text(git(donor, "show-ref", "--verify", "refs/tags/v1.2.3") + "\n")
    work = tmp_path / "scratch"
    audit.build.sparse_source(donor, commit, ["setup.py"], work)
    assert not git(work, "tag", "--list")
    return work, {"tag": "v1.2.3", "revision": commit}, ref


def test_tag_replay_is_private_and_does_not_override_a_ref(sparse):
    repo, record, ref = sparse
    pin = sha256(ref.read_bytes()).hexdigest()
    index = repo / ".git/index"
    before = index.read_bytes()
    result = audit.replay_tag(repo, record, ref, pin)
    assert index.read_bytes() == before
    assert result["git_describe"].startswith("v1.2.3-0-g")
    assert result["expected_version"] == "1.2.3" and not result["setuptools_scm_executed"]
    assert audit.build.git(repo, "status", "--porcelain") == ""
    assert audit.build.git(repo.parent / "donor", "show-ref", "--tags") + "\n" == ref.read_text()
    with pytest.raises(ValueError, match="fresh sparse"):
        audit.replay_tag(repo, record, ref, pin)


@pytest.mark.parametrize("fault", ["tag", "commit", "extra-ref", "pin", "dirty", "staged", "symbolic"])
def test_reject_stale_tag_and_checkouts(sparse, fault):
    repo, record, ref = sparse
    if fault == "tag":
        record["tag"] = "v1.2.4"
    if fault == "commit":
        record["revision"] = "a" * 40
    if fault == "extra-ref":
        ref.write_bytes(ref.read_bytes() * 2)
    if fault in ("dirty", "staged"):
        (repo / "setup.py").write_text("updated\n")
        if fault == "staged":
            audit.build.git(repo, "add", "setup.py")
    if fault == "symbolic":
        link = ref.with_name("link")
        link.symlink_to(ref)
        ref = link
    with pytest.raises(ValueError):
        audit.replay_tag(repo, record, ref, "0" * 64 if fault == "pin" else sha256(ref.read_bytes()).hexdigest())
    assert not audit.build.git(repo, "tag", "--list")


def test_extension_inputs_include_nested_headers_and_never_execute_setup(tmp_path):
    root = tmp_path / audit.CPP
    root.mkdir(parents=True)
    modules = []
    for name in "abcde":
        (root / (name + ".cpp")).write_text('#include "shared.h"\n')
        (root / (name + ".cu")).write_text("#include <cuda.h>\n")
        files = [audit.CPP + name + suffix for suffix in (".cpp", ".cu")]
        modules.append(f"CUDAExtension('curobo.curobolib.{name}_cu', {files!r})")
    (root / "shared.h").write_text('#include "nested.h"\n')
    setup = tmp_path / "setup.py"
    setup.write_text("raise RuntimeError('do not run')\next_modules=[" + ",".join(modules) + "]")
    with pytest.raises(ValueError, match="nested.h"):
        audit.extensions(tmp_path)
    (root / "nested.h").write_text('#include "shared.h"\n')
    assert len(audit.extensions(tmp_path)["modules"]) == 5
    (root / "shared.h").write_text('#include "../indirect.h"\n')
    with pytest.raises(ValueError, match="header"):
        audit.extensions(tmp_path)
    setup.write_text("ext_modules = build_at_runtime()")
    with pytest.raises(ValueError, match="literal"):
        audit.extensions(tmp_path)


@pytest.mark.parametrize("requirement", ["torch>=1.10", "torch>=3", "torch @ https://example.invalid/other.whl"])
def test_build_and_runtime_pins_are_checked_separately_from_catalog_presence(tmp_path, requirement):
    (tmp_path / "pyproject.toml").write_text(
        '[build-system]\nrequires=["setuptools_scm>=6.2"]\nbuild-backend="setuptools.build_meta"\n'
        '[tool.setuptools_scm]\nversion_scheme="no-guess-dev"\nlocal_scheme="dirty-tag"\n')
    (tmp_path / "setup.cfg").write_text(
        "[metadata]\nname=nvidia_curobo\n[options]\ninstall_requires=\n  " + requirement + "\n")
    pins = {"torch": "2.7.1", "setuptools-scm": "8.1.0"}
    if requirement == "torch>=1.10":
        result = audit.requirements(tmp_path, pins, {"torch": "indexed"})
        assert result["missing_declared_packages"] == ["setuptools-scm"]
    else:
        with pytest.raises(ValueError, match="requirement"):
            audit.requirements(tmp_path, pins, {})


VERSION = b"__version__ = '2.7.1+cu126'\ncuda: Optional[str] = '12.6'\n"
EXTENSION = b"raise RuntimeError('do not import')\ndef _get_cuda_arch_flags():\n    supported_arches = ['8.0','8.9','9.0']"
PINS = {"torch": "2.7.1", "nvidia-cuda-runtime-cu12": "12.6.77"}


@pytest.mark.parametrize("targets", ["", "0", "8.9;", "8.9;8.9+PTX", "8.9;1.1", "8.9 --compile", "auto"])
def test_no_device_discovery_or_implicit_fallback(targets, monkeypatch):
    monkeypatch.setenv("TORCH_CUDA_ARCH_LIST", "8.9")
    with pytest.raises(ValueError, match="distinct numeric CUDA targets"):
        audit.target(VERSION, EXTENSION, PINS, targets)


def test_bad_target_fails_before_catalog_or_wheel_reads(monkeypatch):
    monkeypatch.setattr(audit, "MaterialCatalog", lambda *_: pytest.fail("should not open the store"))
    with pytest.raises(SystemExit) as error:
        audit.main(["--material-catalog", "catalog", "--catalog-sha256", "a" * 64,
                    "--tag-ref", "tag", "b" * 64, "--min-free-bytes", "0", "--torch-cuda-arch-list", "8.9;8.9"])
    assert error.value.code == 2


def test_verify_torch_once_and_use_explicit_multi_target_inputs(tmp_path, monkeypatch):
    path = tmp_path / "torch-2.7.1-cp311-cp311-manylinux_2_28_x86_64.whl"
    with ZipFile(path, "w") as wheel:
        wheel.writestr("torch-2.7.1.dist-info/METADATA", "Name: torch\nVersion: 2.7.1\n")
        wheel.writestr("torch-2.7.1.dist-info/WHEEL", "Wheel-Version: 1.0\nTag: cp311-cp311-manylinux_2_28_x86_64\n")
        wheel.writestr("torch/version.py", VERSION)
        wheel.writestr("torch/utils/cpp_extension.py", EXTENSION)
    pin = sha256(path.read_bytes()).hexdigest()
    store = SimpleNamespace(wheels={path.name: pin}, blob=lambda _: path)
    reads = []
    digest = audit.build.copy_digest

    def count(reader):
        reads.append(Path(reader.name))
        return digest(reader)

    monkeypatch.setattr(audit.build, "copy_digest", count)
    settings = audit.torch_target(store, pin, path.name, PINS, "8.0;9.0+PTX")
    assert settings["TORCH_CUDA_ARCH_LIST"] == "8.0;9.0+PTX" and not settings["compiler_checked"]
    assert reads == [path]
    with pytest.raises(ValueError, match="CUDA runtime"):
        audit.target(VERSION, EXTENSION, {**PINS, "nvidia-cuda-runtime-cu12": "12.8.90"}, "8.0")
    path.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="digest"):
        audit.torch_target(store, pin, path.name, PINS, "8.0")


def test_cuda_input_audit_never_runs_the_toolchain_installer():
    script = (audit.build.ROOT / "scripts/setup/cuda_build.py").read_bytes()
    names = audit.cuda_inputs(script + b"\nraise RuntimeError('do not run setup')\n")
    assert len(names) == 3 and any(name.startswith("cuda_nvcc-") for name in names)
    with pytest.raises(ValueError, match="CUDA compiler inputs"):
        audit.cuda_inputs(b"COMPONENTS={}")
