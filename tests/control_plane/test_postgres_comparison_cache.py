"""Shared comparison snapshots, including cold reads with the public API role."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib

from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api
from local_platform.evaluation.comparison.reports import ComparisonReportStore
from local_platform.evaluation.comparison.shared_reports import SharedReportCache
from local_platform.migration.importer import activate
from local_platform.persistence.postgres import connect
from tests.control_plane import test_postgres_split as split
from tests.evaluation.test_evaluation_comparison_reports import SyntheticCore


api_db = split.api_db


def test_concurrent_publication_cold_replacement_and_global_eviction(postgres_credentials, api_db, tmp_path):
    owner = postgres_credentials[0]
    activate(owner, empty=True)
    with ExitStack() as stack:
        def replica(root, core):
            app = FastAPI()
            service = ComparisonReportStore(core, root, {"max_reports": 1}, shared=SharedReportCache(api_db[0]))
            mount_evaluation_comparison_api(app, service)
            return stack.enter_context(TestClient(app))

        source = SyntheticCore()
        source.values["left"][0]["payload"] = "x" * (1024 * 1024 + 8)
        url, request = "/api/protocol-comparisons", {"execution_ids": ["left", "right"]}
        first, second = [replica(tmp_path / name, source) for name in ("a", "b")]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda c: c.post(url, json=request), [first, second]))
        assert [r.status_code for r in results] == [200, 200]
        snapshot = results[0].json()
        assert results[1].json() == snapshot
        download = snapshot["download_url"]
        reference = first.get(download)
        assert reference.status_code == 200 and second.get(download).content == reference.content
        cold = replica(tmp_path / "replacement", None)
        detail = url + "/" + snapshot["id"]
        assert cold.get(detail).json() == snapshot
        assert cold.get(detail + "/executions/left/cases?limit=1").json()["items"] == [source.values["left"][0]]
        assert hashlib.sha256(cold.get(download).content).digest() == hashlib.sha256(reference.content).digest()
        with connect(owner) as db:
            assert db.execute("SELECT max(ordinal) FROM comparison_report_chunks").fetchone()[0] >= 1

        source.values["left"][0]["payload"] = "another version"
        fresh = second.post(url, json=request).json()
        assert fresh["id"] != snapshot["id"]
        assert first.get(download).status_code == cold.get(download).status_code == 410
        with connect(owner) as db:
            assert db.execute("SELECT count(*) FROM comparison_report_chunks WHERE report_id=%s",
                              (snapshot["id"],)).fetchone()[0] == 0
        assert cold.get(fresh["download_url"]).status_code == 200


def test_pre_upgrade_report_is_adopted_once_and_incomplete_publication_rolls_back(postgres_credentials, tmp_path):
    import pytest

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    directory = tmp_path / "old"
    source = SyntheticCore()
    local = ComparisonReportStore(source, directory)
    snapshot = local.create(["left", "right"])
    report_id = snapshot["id"]
    shared = SharedReportCache(owner)
    folder = directory / report_id
    (folder / "report.json").rename(folder / "held")
    with pytest.raises(FileNotFoundError):
        shared.publish(report_id, folder, local.limits)
    assert shared.identity(report_id) is None
    (folder / "held").rename(folder / "report.json")
    assert ComparisonReportStore(None, directory, shared=shared).get(report_id) == snapshot
    assert ComparisonReportStore(None, tmp_path / "cold", shared=shared).get(report_id) == snapshot
