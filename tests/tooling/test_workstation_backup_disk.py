"""Independent source/backup thresholds in the storage CLI, without a database or mount changes."""
import json
from pathlib import Path
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest

from scripts.dev import check_workstation_disk as disk


GIB = 1024**3


@pytest.mark.parametrize("cold,override,overlap,success,warning", [
    (480, False, False, True, False),
    (480, True, False, False, None),
    (512, True, False, True, True),
    (1023, True, False, True, True),
    (1024, True, False, True, False),
    (1025, True, True, False, None),
])
def test_combined_check_keeps_separate_thresholds_and_writes_one_observation(
    monkeypatch, capsys, cold, override, overlap, success, warning
):
    hot_uuid, cold_uuid = uuid4(), uuid4()
    args = ["check", "--mount", "/hot", "--uuid", str(hot_uuid), "--directory", "/hot/data",
            "--stop-bytes", str(350 * GIB), "--warn-bytes", str(400 * GIB),
            "--distinct-mount", "/cold", "--distinct-uuid", str(cold_uuid), "--report-to", "/monitor"]
    if override:
        args += ["--distinct-stop-bytes", str(512 * GIB), "--distinct-warn-bytes", str(1024 * GIB),
                 "--distinct-directory", "/cold/vault", "--distinct-directory", "/cold/objects"]
    seen = []

    def check(path, uuid, stop, warn, directories=()):
        seen.append((path, uuid, stop, warn, directories))
        capacity = (650 if path == Path("/hot") else cold) * GIB
        if capacity < stop:
            raise ValueError("below its stop watermark")
        return {"uuid": str(uuid), "source": str(path), "available_bytes": capacity, "below_warning": capacity < warn}

    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(disk, "check_mount", check)
    monkeypatch.setattr(disk, "physical_disks", lambda name: {"same" if overlap else name})
    report = Mock()
    monkeypatch.setattr(disk, "report_observation", report)
    assert disk.main() == (0 if success else 1)
    assert seen == [
        (Path("/hot"), hot_uuid, 350 * GIB, 400 * GIB, [Path("/hot/data")]),
        (Path("/cold"), cold_uuid, (512 if override else 350) * GIB, (1024 if override else 400) * GIB,
         [Path("/cold/vault"), Path("/cold/objects")] if override else []),
    ]
    control = capsys.readouterr()
    if not success:
        report.assert_called_once_with(Path("/monitor"), None)
        assert not control.out and ("independent" if overlap else "watermark") in control.err
        return
    observation = json.loads(control.out)
    report.assert_called_once_with(Path("/monitor"), observation)
    assert observation["uuid"] == str(hot_uuid) and not observation["below_warning"]
    assert observation["distinct_volume"]["uuid"] == str(cold_uuid)
    assert observation["distinct_volume"]["below_warning"] is warning


@pytest.mark.parametrize("extra", [
    ["--distinct-directory", "/cold"],
    ["--distinct-stop-bytes", "5", "--distinct-warn-bytes", "10"],
    ["--distinct-mount", "/cold", "--distinct-uuid", str(uuid4()), "--distinct-stop-bytes", "5"],
    ["--distinct-mount", "/cold", "--distinct-uuid", str(uuid4()), "--distinct-warn-bytes", "10"],
])
def test_partial_backup_arguments_fail_before_any_io(monkeypatch, extra):
    monkeypatch.setattr(sys, "argv", ["check", "--mount", "/hot", "--uuid", str(uuid4()),
                                      "--stop-bytes", "1", "--warn-bytes", "2", *extra])
    monkeypatch.setattr(disk, "check_mount", lambda *_: pytest.fail("unexpected disk check"))
    with pytest.raises(SystemExit) as exc:
        disk.main()
    assert exc.value.code == 2
