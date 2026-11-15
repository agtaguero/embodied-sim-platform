"""Real registration inventories keep provider adapters and task parameters separate."""
import json
from pathlib import Path
import shutil

import pytest

from local_platform.generation import provider_registry as registry
from local_platform.generation.identity import worker_code_identity
from local_platform.native.source_identity import _executed_files, _imports


ROOT = Path(__file__).resolve().parents[2]
REGISTRATIONS = {
    path.stem: json.loads(path.read_text())
    for path in sorted((ROOT / "local_platform/generation/providers").glob("*.json"))
}
MODULES = {value["module"] for value in REGISTRATIONS.values()}


def provider_owner(name):
    prefix = "local_platform/generation/"
    if name.startswith(prefix):
        module = name[len(prefix):].split("/", 1)[0].removesuffix(".py")
        if module in MODULES:
            return module
    return None


@pytest.mark.parametrize("provider", sorted(REGISTRATIONS))
def test_provider_sources_and_imports_never_reach_a_different_registered_adapter(provider):
    selected = REGISTRATIONS[provider]["module"]
    sources = registry.code_sources(provider)
    for name in sources:
        owner = provider_owner(name)
        assert owner is None or owner == selected, (provider, name, owner)
        if not name.endswith(".py"):
            continue
        module = name.removesuffix(".py").replace("/", ".")
        for dependency in _imports((ROOT / name).read_bytes(), module, module.rsplit(".", 1)[0]):
            for target in _executed_files(ROOT, dependency):
                owner = provider_owner(target)
                assert owner is None or owner == selected, (provider, name, target)
                # Shared packages are explicit code, including every executed __init__.
                if any(part.endswith("_shared") for part in Path(target).parts):
                    assert target in sources, (provider, name, "unbound shared dependency", target)


@pytest.mark.parametrize("provider", [name for name in sorted(REGISTRATIONS)
    if name.startswith("maniskill_official_ppo")
    or name.startswith("maniskill_source_replay_")])
def test_maniskill_provider_binds_only_its_own_parameter_file(provider):
    module = REGISTRATIONS[provider]["module"]
    family = "ppo" if module.startswith("native_ppo") else "replay"
    prefix = f"config/generation/maniskill-{family}-profiles/"
    profiles = {name for name in registry.code_sources(provider) if name.startswith(prefix)}
    assert profiles == {prefix + module + ".json"}
    assert not (ROOT / f"config/generation/maniskill-{family}-profiles.json").exists()


def copy_sources(root, providers):
    for name in set().union(*(set(registry.code_sources(provider)) for provider in providers)):
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination)


@pytest.mark.parametrize("selected,unrelated", [
    ("maniskill_official_ppo_push", "maniskill_official_ppo_pull"),
    ("maniskill_source_replay_pushcube_joint", "maniskill_source_replay_pullcube_joint"),
    ("robotwin_expert", "robotwin_adjust_bottle_expert"),
    ("libero_source_replay", "libero_registry_source_replay"),
])
@pytest.mark.parametrize("changed", ["registration", "adapter"])
def test_real_provider_edits_invalidate_only_the_selected_adapter(tmp_path, selected, unrelated, changed):
    copy_sources(tmp_path, [selected, unrelated])
    before = {provider: registry.code_identity(provider, tmp_path) for provider in (selected, unrelated)}
    worker_before = worker_code_identity(tmp_path)
    path = (tmp_path / f"local_platform/generation/providers/{selected}.json" if changed == "registration"
            else registry._module_source(REGISTRATIONS[selected]["module"], tmp_path))
    if path.is_dir():
        path /= "__init__.py"
    path.write_text(path.read_text() + "\n")
    assert registry.code_identity(selected, tmp_path) != before[selected]
    assert registry.code_identity(unrelated, tmp_path) == before[unrelated]
    assert worker_code_identity(tmp_path) == worker_before


@pytest.mark.parametrize("selected,unrelated,family", [
    ("maniskill_official_ppo_push", "maniskill_official_ppo_pull", "ppo"),
    ("maniskill_source_replay_pushcube_joint", "maniskill_source_replay_pullcube_joint", "replay"),
])
def test_task_parameter_edits_do_not_invalidate_sibling_providers(tmp_path, selected, unrelated, family):
    copy_sources(tmp_path, [selected, unrelated])
    before = {provider: registry.code_identity(provider, tmp_path) for provider in (selected, unrelated)}
    path = tmp_path / f"config/generation/maniskill-{family}-profiles/{REGISTRATIONS[selected]['module']}.json"
    path.write_text(path.read_text() + "\n")
    assert registry.code_identity(selected, tmp_path) != before[selected]
    assert registry.code_identity(unrelated, tmp_path) == before[unrelated]


def test_shared_observation_edits_invalidate_actual_dependents_and_leave_worker_unchanged(tmp_path):
    dependents = ("maniskill_official_ppo_push", "maniskill_source_replay_pushcube_joint")
    unrelated = "libero_source_replay"
    providers = (*dependents, unrelated)
    copy_sources(tmp_path, providers)
    before = {provider: registry.code_identity(provider, tmp_path) for provider in providers}
    worker_before = worker_code_identity(tmp_path)
    path = tmp_path / "local_platform/generation/maniskill_shared/common.py"
    path.write_text(path.read_text() + "\n# changed observation contract\n")
    for provider in dependents:
        assert registry.code_identity(provider, tmp_path) != before[provider]
    assert registry.code_identity(unrelated, tmp_path) == before[unrelated]
    assert worker_code_identity(tmp_path) == worker_before
