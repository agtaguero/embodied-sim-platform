"""New admission evidence names reports relative to the project, not one checkout."""
from scripts.validation import validate_generation_capability as validation


def test_reports_inside_the_project_are_recorded_relative(tmp_path):
    inside = validation.ROOT / '.local-data/validation/run/report.json'
    assert validation._evidence_path(inside) == '.local-data/validation/run/report.json'
    assert validation._evidence_path(tmp_path / 'report.json') == str((tmp_path / 'report.json').resolve())
