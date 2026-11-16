import json
import sys
from types import SimpleNamespace

import pytest

from local_platform.generation import catalog, provider_registry as registry, worker


@pytest.fixture
def repository(tmp_path):
    for name in (*registry.COMMON_SOURCES, "local_platform/generation/expert.py", "local_platform/helper.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# installed source\n")
    directory = tmp_path / "local_platform/generation/providers"
    directory.mkdir()
    value = {"schema_version": registry.SCHEMA, "id": "example", "module": "expert",
             "sources": ["local_platform/helper.py"], "resource_mode": "cpu_shared"}
    (directory / "example.json").write_text(json.dumps(value))
    return tmp_path


def registration_path(root):
    return root / "local_platform/generation/providers/example.json"


@pytest.mark.parametrize("provider,module", [
    ("maniskill_motionplanning", "native_maniskill"), ("robotwin_expert", "native_robotwin"),
])
def test_existing_registrations_preserve_dispatch_and_have_scoped_identity(provider, module):
    assert registry.registration(provider)["module"] == module
    assert registry.load_provider(provider).__name__ == "local_platform.generation." + module
    assert catalog.code_identity(provider) == registry.code_identity(provider)


def test_every_provider_declares_its_actual_cpu_or_gpu_requirement():
    for path in (registry.ROOT / "local_platform/generation/providers").glob("*.json"):
        value = registry.registration(path.stem)
        expected = "gpu" if path.stem.startswith(("maniskill_", "robotwin_")) else "cpu_shared"
        assert value["resource_mode"] == registry.resource_mode(path.stem) == expected


def test_resource_requirement_changes_invalidate_provider_identity(repository):
    before = registry.code_identity("example", repository)
    path = registration_path(repository)
    value = json.loads(path.read_text())
    value["resource_mode"] = "gpu"
    path.write_text(json.dumps(value))
    assert registry.code_identity("example", repository) != before


@pytest.mark.parametrize("provider", ["../expert", "foo.bar", "os/path", "/tmp/expert", "", None])
def test_request_provider_cannot_select_arbitrary_module(provider, repository, monkeypatch):
    monkeypatch.setattr(registry, "ROOT", repository)
    monkeypatch.setattr(registry.importlib, "import_module", lambda name: pytest.fail("Unregistered import"))
    with pytest.raises(ValueError):
        registry.load_provider(provider)
    with pytest.raises(ValueError, match="not registered"):
        registry.load_provider("unknown")


@pytest.mark.parametrize("field,value", [
    ("module", "os.path"), ("module", "../outside"), ("module", "/tmp/outside"),
    ("module", "native-hyphen"), ("id", "different"), ("schema_version", "future"),
    ("sources", "local_platform/helper.py"), ("sources", ["local_platform/helper.py"] * 2),
    ("resource_mode", "exclusive"), ("resource_mode", "unknown"),
    ("extra", "ignored"), ("catalog", "not-a-declaration"), ("catalog", []),
])
def test_registration_schema_is_strict(repository, field, value):
    path = registration_path(repository)
    data = json.loads(path.read_text())
    data[field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        registry.registration("example", repository)


@pytest.mark.parametrize("source", ["/etc/passwd", "../outside.py", "local_platform/../outside.py",
                                     "local_platform//helper.py", "local_platform\\helper.py",
                                     ".local-data/private.json", "local_platform/missing.py"])
def test_source_dependencies_reject_traversal_and_missing_paths(repository, source):
    path = registration_path(repository)
    data = json.loads(path.read_text())
    data["sources"] = [source]
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        registry.code_identity("example", repository)


def test_source_symlinks_and_duplicate_json_fields_are_rejected(repository, tmp_path):
    helper = repository / "local_platform/helper.py"
    helper.unlink()
    helper.symlink_to(repository / "local_platform/generation/expert.py")
    with pytest.raises(ValueError, match="symbolic links"):
        registry.code_identity("example", repository)
    registration_path(repository).write_text('{"id":"example","id":"example"}')
    with pytest.raises(ValueError, match="Invalid provider registration"):
        registry.registration("example", repository)


def test_unrelated_registration_and_implementation_leave_existing_capability_valid(repository, monkeypatch):
    monkeypatch.setattr(worker, "__file__", str(repository / "local_platform/generation/worker.py"))
    before = registry.code_identity("example", repository)
    frozen = {"execution": {"python": sys.executable, "versions": {}},
              "worker_code_sha256": worker.code_identity()}
    worker.verify_runtime(frozen)
    other = {"schema_version": registry.SCHEMA, "id": "unrelated", "module": "new_expert", "sources": [], "resource_mode": "cpu_shared"}
    directory = repository / "local_platform/generation"
    (directory / "providers/unrelated.json").write_text(json.dumps(other))
    # An unrelated registration is outside the frozen worker and selected provider.
    worker.verify_runtime(frozen)
    assert registry.code_identity("example", repository) == before
    (directory / "new_expert.py").write_text("# unrelated provider\n")
    assert registry.code_identity("example", repository) == before


def test_worker_rechecks_selected_provider_before_import(repository, monkeypatch):
    monkeypatch.setattr(registry, "ROOT", repository)
    frozen = {"recipe": {"provider": "example"},
              "execution": {"code_sha256": registry.code_identity("example", repository)}}
    worker.verify_provider(frozen)
    (repository / "local_platform/helper.py").write_text("# changed execution dependency\n")
    with pytest.raises(ValueError, match="Selected generation provider changed"):
        worker.verify_provider(frozen)


@pytest.mark.parametrize("change", ["bytes", "symlink"])
def test_extracted_native_dependency_remains_bound_to_its_provider(repository, monkeypatch, change):
    monkeypatch.setattr(worker, "__file__", str(repository / "local_platform/generation/worker.py"))
    (repository / "local_platform/generation/expert.py").write_text(
        "from local_platform.native.helper import execute\n")
    helper = repository / "local_platform/native/helper.py"
    leaf = repository / "local_platform/native/leaf.py"
    helper.write_text("from .leaf import execute\n")
    leaf.write_text("def execute(): return 1\n")
    frozen_provider, frozen_worker = registry.code_identity("example", repository), worker.code_identity()
    if change == "bytes":
        leaf.write_text("def execute(): return 2\n")
        assert registry.code_identity("example", repository) != frozen_provider
    else:
        leaf.unlink()
        leaf.symlink_to(repository / "local_platform/helper.py")
        with pytest.raises(ValueError, match="ordinary file"):
            registry.code_identity("example", repository)
    assert worker.code_identity() == frozen_worker


@pytest.mark.parametrize("source", [
    "local_platform/generation/providers/example.json", "local_platform/generation/expert.py",
    "local_platform/helper.py", *registry.COMMON_SOURCES,
])
def test_selected_registration_implementation_dependencies_and_common_code_invalidate(repository, source):
    before = registry.code_identity("example", repository)
    path = repository / source
    path.write_text(path.read_text() + "\n")
    assert registry.code_identity("example", repository) != before


def test_package_helpers_and_assets_are_covered_but_python_cache_is_not(repository):
    module = repository / "local_platform/generation/expert.py"
    module.unlink()
    package = module.with_suffix("")
    package.mkdir()
    (package / "__init__.py").write_text("# package\n")
    asset = package / "robot.xml"
    asset.write_text("<robot/>\n")
    before = registry.code_identity("example", repository)
    (package / "__pycache__").mkdir()
    (package / "__pycache__/helper.pyc").write_bytes(b"cache")
    assert registry.code_identity("example", repository) == before
    asset.write_text("<robot changed='yes'/>\n")
    assert registry.code_identity("example", repository) != before
    (package / "alias.py").symlink_to(repository / "local_platform/helper.py")
    with pytest.raises(ValueError, match="symbolic links"):
        registry.code_identity("example", repository)


def test_loader_checks_imported_checkout_and_fixed_generate_entrypoint(repository, monkeypatch):
    monkeypatch.setattr(registry, "ROOT", repository)
    module = SimpleNamespace(__file__=repository / "local_platform/generation/expert.py", generate=lambda *a: {})
    calls = []

    def imported(name):
        calls.append(name)
        return module

    monkeypatch.setattr(registry.importlib, "import_module", imported)
    assert registry.load_provider("example") is module
    assert calls == ["local_platform.generation.expert"]
    module.__file__ = repository / "other-checkout/expert.py"
    with pytest.raises(ValueError, match="different source checkout"):
        registry.load_provider("example")
    module.__file__ = repository / "local_platform/generation/expert.py"
    module.generate = None
    with pytest.raises(ValueError, match="does not define generate"):
        registry.load_provider("example")
