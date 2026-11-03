import importlib.util
from pathlib import Path


spec = importlib.util.spec_from_file_location('runtime_isolation_audit',
    Path(__file__).resolve().parents[1] / 'scripts/validation/audit_runtime_isolation.py')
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


def test_current_settings_are_checked_but_historical_report_is_not(tmp_path):
    root = project(tmp_path)
    data = root / '.local-data'
    data.mkdir()
    (data / 'old-report.json').write_text('{"python":"/home/old/python"}')
    assert audit_module.audit(root, probe=False)['passed']
    (data / 'settings.json').write_text('{"runtimes":{"x":{"python":"/home/old/python"}}}')
    result = audit_module.audit(root, probe=False)
    assert result['violations'][0]['kind'] == 'external_setting'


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
