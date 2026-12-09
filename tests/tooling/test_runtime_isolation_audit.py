import importlib.util
import json
from pathlib import Path


spec = importlib.util.spec_from_file_location('runtime_isolation_audit',
    Path(__file__).resolve().parents[2] / 'scripts/validation/audit_runtime_isolation.py')
audit_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_module)


def project(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    (root / '.sim-platform-root').touch()
    (root / '.runtimes').mkdir()
    return root


def test_transitive_external_link_is_rejected(tmp_path):
    root = project(tmp_path)
    external = tmp_path / 'external'
    external.write_text('runtime data')
    (root / '.runtimes/one').symlink_to(external)
    (root / '.runtimes/two').symlink_to('one')
    result = audit_module.audit(root, probe=False)
    assert not result['passed']
    assert len(result['violations']) == 2


def test_local_links_and_system_python_are_allowed(tmp_path):
    root = project(tmp_path)
    (root / '.runtimes/asset').write_text('asset')
    (root / '.runtimes/link').symlink_to('asset')
    (root / '.runtimes/python').symlink_to('/usr/bin/python3')
    assert audit_module.audit(root, probe=False)['passed']


def test_current_settings_are_checked_but_historical_report_is_not(tmp_path, monkeypatch):
    monkeypatch.delenv('SIM_PLATFORM_DATA', raising=False)
    root = project(tmp_path)
    data = root / '.local-data/platform'
    data.mkdir(parents=True)
    (data.parent / 'settings.json').write_text('{"python":"/home/old/python"}')
    empty = audit_module.audit(root, probe=False)
    assert empty['passed'] and not empty['settings_present']
    (data / 'settings.json').write_text('{"runtimes":{"x":{"python":"/home/old/python"}}}')
    result = audit_module.audit(root, probe=False)
    assert result['settings_present'] and result['settings_path'] == str(data / 'settings.json')
    assert not result['passed']
    assert result['violations'] == [dict(kind='external_setting', path='/runtimes/x/python', target='/home/old/python')]


def test_audit_selects_environment_instance_and_explicit_override(tmp_path, monkeypatch):
    root = project(tmp_path)
    instance = tmp_path / 'instance'
    instance.mkdir()
    (instance / 'settings.json').write_text('{"runtimes":{"libero":{"python":"/outside/python"}}}')
    monkeypatch.setenv('SIM_PLATFORM_DATA', str(instance))
    selected = audit_module.audit(root, probe=False)
    assert not selected['passed'] and selected['settings_path'] == str(instance / 'settings.json')
    override = audit_module.audit(root, probe=False, data_dir=root)
    assert override['passed'] and override['settings_path'] == str(root / 'settings.json')


def test_editable_finder_outside_project_is_rejected(tmp_path):
    root = project(tmp_path)
    packages = root / '.runtimes/test/lib/python3.11/site-packages'
    packages.mkdir(parents=True)
    (packages / '__editable___test_finder.py').write_text("MAPPING = {'test': '/home/old/project/test'}")
    result = audit_module.audit(root, probe=False)
    assert result['violations'][0]['kind'] == 'external_import_path'


def test_conda_overlay_link_requires_valid_installed_counterpart(tmp_path):
    root = project(tmp_path)
    package = root / '.cache/conda/python-build'
    (package / 'info').mkdir(parents=True)
    (package / 'info/index.json').write_text('{}')
    (package / 'compiler_compat').mkdir()
    (package / 'compiler_compat/ld').symlink_to('../bin/ld')
    assert not audit_module.audit(root, probe=False)['passed']
    installed = root / '.runtimes/conda/runtime'
    (installed / 'compiler_compat').mkdir(parents=True)
    (installed / 'bin').mkdir()
    (installed / 'bin/ld').write_text('linker')
    (installed / 'compiler_compat/ld').symlink_to('../bin/ld')
    result = audit_module.audit(root, probe=False)
    assert result['passed']
    assert len(result['uninstalled_package_overlay_links']) == 1

def test_audit_checks_relative_native_and_visual_model_locations(tmp_path, monkeypatch):
    root = project(tmp_path)
    data = tmp_path / "instance"
    data.mkdir()
    (root / ".models").mkdir()
    (root / ".models/model.bin").touch()
    native = root / ".models/binding.json"
    native.write_text(json.dumps({"model_root": ".models", "tokenizer_path": ".models/model.bin"}))
    (data / "settings.json").write_text(json.dumps({"robotwin_execution": {"binding_path": ".models/binding.json"}}))
    registry = root / ".models/maniskill-visual.json"
    registry.write_text(json.dumps({"rgb": {"path": "model.bin"}}))
    monkeypatch.chdir(data)
    assert audit_module.audit(root, data_dir=data, probe=False)["passed"]
    registry.write_text(json.dumps({"rgb": {"path": "../outside"}}))
    native.write_text(json.dumps({"model_root": "../outside"}))
    result = audit_module.audit(root, data_dir=data, probe=False)
    assert {v["path"] for v in result["violations"]} == {"/robotwin_execution/binding/model_root", ".models/maniskill-visual.json"}
