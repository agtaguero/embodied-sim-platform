"""Shared comparison snapshots, including cold reads with the public API role."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import hashlib

from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api
from local_platform.evaluation.comparison.reports import ComparisonReportStore
from local_platform.evaluation.comparison.shared_reports import SharedReportCache
from local_platform.migration.importer import activate
from local_platform.persistence.postgres import Sessions, connect
from tests.control_plane import test_postgres_split as split
from tests.evaluation.test_evaluation_comparison_reports import SyntheticCore


api_db = split.api_db


def test_concurrent_publication_cold_replacement_and_global_eviction(postgres_credentials, api_db, tmp_path):
    owner = postgres_credentials[0]
    activate(owner, empty=True)
    with ExitStack() as stack:
        def replica(root, core):
            app = FastAPI()
            service = ComparisonReportStore(core, root, {"max_reports": 1}, shared=SharedReportCache(stack.enter_context(closing(Sessions(api_db[0])))))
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
        episodes = cold.get(detail + "/episodes?task_id=test-task&limit=1").json()
        assert episodes["total"] == 3 and set(episodes["items"][0]["cases"]) == {"left", "right"}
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
    with closing(Sessions(owner)) as sessions:
        shared = SharedReportCache(sessions)
        folder = directory / report_id
        (folder / "report.json").rename(folder / "held")
        with pytest.raises(FileNotFoundError):
            shared.publish(report_id, folder, local.limits)
        assert shared.identity(report_id) is None
        (folder / "held").rename(folder / "report.json")
        assert ComparisonReportStore(None, directory, shared=shared).get(report_id) == snapshot
        assert ComparisonReportStore(None, tmp_path / "cold", shared=shared).get(report_id) == snapshot


def test_replica_restores_corruption_and_revalidates_cached_reads_during_failover(postgres_credentials, tmp_path, monkeypatch):
    import os
    from pathlib import Path
    import pytest
    from fastapi import HTTPException
    from local_platform.evaluation.comparison.shared_reports import SharedReportUnavailable
    from local_platform.evaluation.comparison import reports

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    source = SyntheticCore()
    with closing(Sessions(owner)) as sessions:
        shared = SharedReportCache(sessions)
        store = ComparisonReportStore(source, tmp_path / "reports", shared=shared)
        first = store.create(["left", "right"])
        assert store.get(first["id"]) == first
        path = store.directory / first["id"] / "report.json"
        original = path.read_bytes()
        path.chmod(0o600)
        path.write_bytes(b"!" + original[1:])
        assert store.get(first["id"]) == first and path.read_bytes() == original
        hashes = []
        file_hash = reports._file_hash
        def observed(file):
            hashes.append(Path(os.readlink("/proc/self/fd/" + str(file.fileno()))).parent)
            return file_hash(file)
        monkeypatch.setattr(reports, "_file_hash", observed)
        source.values["left"][0]["more"] = "new"
        second = store.create(["left", "right"])
        assert store.get(second["id"]) == second and path.parent not in hashes

        with sessions.borrow() as db:
            pid = db.info.backend_pid
        with connect(owner) as observer:
            assert observer.execute("SELECT pg_terminate_backend(%s, 2000)", (pid,)).fetchone()[0]
        assert store.get(first["id"]) == first
        assert shared.identity(first["id"]) is not None

        def unavailable(_):
            raise SharedReportUnavailable()
        monkeypatch.setattr(shared, "identity", unavailable)
        assert store.get(first["id"]) == first
        with pytest.raises(HTTPException) as cold:
            store.get("pcr-" + "0" * 64)
        assert cold.value.status_code == 503
        deadline = reports.time.monotonic() + 31
        monkeypatch.setattr(reports.time, "monotonic", lambda: deadline)
        with pytest.raises(HTTPException) as expired:
            store.get(first["id"])
        assert expired.value.status_code == 503


def test_expired_legacy_hydration_reads_only_metadata(postgres_credentials, tmp_path, monkeypatch):
    import shutil
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    from local_platform.evaluation.comparison import reports

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    local = ComparisonReportStore(SyntheticCore(), tmp_path / "old", {"ttl_seconds": 5})
    snapshot = local.create(["left", "right"])
    requests = []
    def hydrate(path, *, max_bytes):
        requests.append(path.name)
        assert path.name == "metadata.json"
        path.parent.mkdir()
        shutil.copyfile(local.directory / snapshot["id"] / path.name, path)
    core = SimpleNamespace(manager=SimpleNamespace(domain_files=SimpleNamespace(hydrate=hydrate)))
    with closing(Sessions(owner)) as sessions:
        store = ComparisonReportStore(core, tmp_path / "replacement", shared=SharedReportCache(sessions))
        after = reports.time.time() + 10
        monkeypatch.setattr(reports.time, "time", lambda: after)
        with pytest.raises(HTTPException) as expired:
            store.get(snapshot["id"])
        assert expired.value.status_code == 410
        assert requests == ["metadata.json"]
        assert not (store.legacy_directory / snapshot["id"]).exists()


def test_legacy_download_allows_other_reports_to_be_read(postgres_credentials, tmp_path):
    from fastapi import HTTPException
    import pytest
    import shutil
    from threading import Event
    from types import SimpleNamespace

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    source = SyntheticCore()
    local = ComparisonReportStore(source, tmp_path / "old")
    old = local.create(["left", "right"])
    started, release = Event(), Event()
    def hydrate(path, *, max_bytes):
        if path.parent.name != old['id']:
            return []
        path.parent.mkdir(exist_ok=True)
        if path.name == "index.sqlite3":
            started.set()
            assert release.wait(5)
        shutil.copyfile(local.directory / old["id"] / path.name, path)
    source.manager = SimpleNamespace(domain_files=SimpleNamespace(hydrate=hydrate))
    source.values["left"][0]["new"] = True
    with closing(Sessions(owner)) as sessions, ThreadPoolExecutor(2) as pool:
        store = ComparisonReportStore(source, tmp_path / "new", shared=SharedReportCache(sessions))
        ready = store.create(["left", "right"])
        assert store.get(ready["id"]) == ready
        recovering = pool.submit(store.get, old["id"])
        try:
            assert started.wait(2)
            assert pool.submit(store.get, ready["id"]).result(timeout=2) == ready
            missing = old["id"][:5] + ("0" if old["id"][5] != "0" else "1") + old["id"][6:]
            with pytest.raises(HTTPException) as absent:
                pool.submit(store.get, missing).result(timeout=2)
            assert absent.value.status_code == 410
            assert not store._evict(store.legacy_directory / old["id"])
        finally:
            release.set()
        assert recovering.result() == old


def test_unreadable_entry_survives_unrelated_publication_and_cold_restore(postgres_credentials, tmp_path,
                                                                         monkeypatch, caplog):
    import errno
    import os
    import pytest
    from fastapi import HTTPException

    owner = postgres_credentials[0]
    activate(owner, empty=True)
    source = SyntheticCore()
    with closing(Sessions(owner)) as sessions:
        for backend in ("local", "shared"):
            shared = SharedReportCache(sessions) if backend == "shared" else None
            store = ComparisonReportStore(source, tmp_path / backend, {"max_reports": 2}, shared=shared)
            first = store.create(["left", "right"])
            assert store.get(first["id"]) == first
            directory = store.directory / first["id"]
            info = directory.stat()
            original = os.open
            def deny_metadata(name, flags, *args, dir_fd=None, **kwargs):
                if name == "metadata.json" and dir_fd is not None and os.path.samestat(info, os.fstat(dir_fd)):
                    raise PermissionError(errno.EACCES, "Unreadable metadata")
                return original(name, flags, *args, dir_fd=dir_fd, **kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(os, "open", deny_metadata)
                with pytest.raises(HTTPException) as unavailable:
                    store.get(first["id"])
                assert unavailable.value.status_code == 503
                source.values["left"][0]["changed"] = backend
                second = store.create(["left", "right"])
                assert store.get(second["id"]) == second
                assert first["id"] in caplog.text and directory.is_dir()
                if shared is None:
                    source.values["left"][0]["changed"] = "another"
                    third = store.create(["left", "right"])
                    assert store.get(third["id"]) == third
                    assert not (store.directory / second["id"]).exists()
            assert store.get(first["id"]) == first
