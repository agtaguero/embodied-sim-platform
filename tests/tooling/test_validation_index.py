import json
from pathlib import Path

from scripts.dev.index_validation import MAX_BYTES, inventory, problems

ROOT = Path(__file__).resolve().parents[2]


def test_new_validation_records_follow_the_project_contract():
    assert problems(ROOT) == []
    rows = inventory(ROOT)
    assert rows and len({row['path'] for row in rows}) == len(rows)


def test_legacy_exception_does_not_allow_new_oversize_or_undated_records(tmp_path):
    folder = tmp_path / 'docs/validation'
    folder.mkdir(parents=True)
    fixture = tmp_path / 'tests/fixtures'
    fixture.mkdir(parents=True)
    (fixture / 'validation-legacy-files.json').write_text(json.dumps({'paths': ['docs/validation/old.json']}))
    (folder / 'old.json').write_text('{}')
    (folder / 'new.json').write_text('{}')
    (folder / 'validation-tooling-index-20261115.json').write_bytes(b' ' * (MAX_BYTES + 1))
    assert len(problems(tmp_path)) == 2
