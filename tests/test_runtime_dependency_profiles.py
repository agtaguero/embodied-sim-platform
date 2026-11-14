from scripts.setup.check_runtime_dependencies import evaluate


def inventory(requires, versions):
    return {'marker_environment': {'extra': ''}, 'distributions': [
        {'name': name, 'version': version, 'requires': requires.get(name, [])}
        for name, version in versions.items()]}


def test_training_scope_does_not_hide_a_runtime_conflict():
    profile = {'require': ['numpy==2.2.5'], 'upstream_compatibility_exceptions': {'training': ['numpy==1.23.2']}}
    packages = inventory({'training': ['numpy==1.23.2', 'protobuf>=3.20']},
                         {'training': '1', 'numpy': '2.2.5', 'protobuf': '3.19.6'})
    result = evaluate(packages, profile)
    assert not result['passed']
    assert result['failures'][0]['requirement'] == 'protobuf>=3.20'
    assert len(result['upstream_compatibility_exceptions']) == 1


def test_changed_official_requirement_requires_review():
    profile = {'upstream_compatibility_exceptions': {'training': ['numpy==1.23.2']}}
    result = evaluate(inventory({'training': ['numpy==1.24']}, {'training': '1', 'numpy': '1.24'}), profile)
    assert not result['passed']
    assert result['failures'][0]['error'].startswith('declared exception not found')


def test_profile_pin_cannot_be_satisfied_by_training_exception():
    profile = {'require': ['numpy==2.2.5'], 'upstream_compatibility_exceptions': {'training': ['numpy==1.23.2']}}
    result = evaluate(inventory({'training': ['numpy==1.23.2']}, {'training': '1', 'numpy': '1.23.2'}), profile)
    assert not result['passed'] and result['failures'][0]['package'] == 'runtime-profile'
