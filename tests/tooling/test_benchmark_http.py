"""The local native HTTP gate requires real runs for its selected benchmarks."""
import io
import json
import sys

import pytest

from scripts.validation import validate_benchmark_http as gate


@pytest.mark.parametrize("catalog,selected,status,completed,passed,missing", [
    ({}, [], "succeeded", False, False, []),
    ({"libero": False}, [], "succeeded", False, False, []),
    ({"libero": False}, ["libero"], "succeeded", False, False, []),
    ({"libero": True}, ["absent"], "succeeded", False, False, ["absent"]),
    ({"libero": True}, ["libero", "absent"], "succeeded", False, False, ["absent"]),
    ({"libero": True, "maniskill": False}, ["libero", "maniskill"], "succeeded", False, False, []),
    ({"libero": True, "maniskill": False}, [], "succeeded", True, True, []),
    ({"libero": True}, ["libero"], "failed", True, False, []),
    ({"libero": True, "maniskill": True}, ["libero", "maniskill"], "succeeded", True, True, []),
])
def test_http_acceptance_covers_requested_runs(tmp_path, monkeypatch, catalog, selected, status, completed, passed, missing):
    submitted = []

    class Client:
        def open(self, path, *, body=None, **kwargs):
            if path == "/api/health":
                value = {"healthy": True}
            elif path.startswith("/api/benchmarks?"):
                value = {"items": [{"id": key, "tasks": [{"id": key, "available": available}],
                                    "backends": [{"id": "native", "reason": "missing runtime"}],
                                    "manifest_sha256": "sha"} for key, available in catalog.items()]}
            elif path == "/api/runs":
                submitted.append(body["benchmark_id"])
                value = {"id": body["benchmark_id"], "status": status, "result": {"episodes": [],
                         "provenance": {"is_mock": False, "task_manifest_sha256": "sha", "task": body["task_id"]}}}
            elif path.endswith("/media"):
                value = {}
            elif path.endswith("/preview.jpg"):
                return io.BytesIO(b"\xff\xd8" + bytes(1000))
            else:
                pytest.fail(path)
            return io.BytesIO(json.dumps(value).encode())

    out = tmp_path / "acceptance"
    monkeypatch.setattr(gate, "PlatformHTTP", lambda *args: Client())
    monkeypatch.setattr(sys, "argv", ["validate", "--output", str(out),
                                      *(v for name in selected for v in ("--benchmark", name))])
    assert gate.main() == int(not passed)
    report = json.loads((out / "report.json").read_text())
    assert report["completed"] is completed and report["passed"] is passed
    assert report["missing_benchmarks"] == missing
    assert report["requested_benchmarks"] == sorted(selected)
    assert submitted == [name for name, ready in catalog.items() if ready and (not selected or name in selected)]
    assert [item["id"] for item in report["unavailable"]] == [
        name for name, ready in catalog.items() if not ready and (not selected or name in selected)]
    if not submitted:
        assert report["error"] == "No native benchmark ran"
