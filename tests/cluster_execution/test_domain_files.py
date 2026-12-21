"""A retained revision may describe thousands of files in one worker publication."""

from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles, DomainFileTooLarge
from local_platform.cluster_execution.artifact_store.repository import artifact_ref


@pytest.fixture
def publication(tmp_path):
    rows, bodies, revisions = [], {}, {}

    def publish(names):
        artifact = str(uuid4())
        ref = artifact_ref("default", artifact, 1)
        entries = []
        for name in names:
            path = "datasets/" + name
            content = name.encode()
            member = "data/" + name
            key = uuid4().hex
            bodies[key, "published"] = content
            identity = dict(size_bytes=len(content), sha256=sha256(content).hexdigest())
            rows.append(dict(path=path, artifact_id=artifact, revision=1, file_path=member, **identity))
            entries.append(dict(path=member, object_key=key, version_id="published", **identity))
        revisions[ref] = dict(project_id="default", artifact_id=artifact, revision=1, files=entries)
        return revisions[ref]

    def read(key, version, size, checksum, *, output):
        raw = bodies[key, version]
        assert (len(raw), sha256(raw).hexdigest()) == (size, checksum)
        output.write(raw)

    store = Mock()
    store.resolve.side_effect = lambda project, ref: revisions[ref]
    store.objects.exact.side_effect = read
    domain = DomainFiles(store, tmp_path)
    domain.lookup = lambda name, tree=False: [
        row for row in rows if row["path"] == name or tree and row["path"].startswith(name + "/")
    ]
    return SimpleNamespace(files=domain, store=store, rows=rows, publish=publish, root=tmp_path / "datasets")


def test_read_indexes_one_revision_once_but_revalidates_next_read(publication):
    p = publication
    revision = p.publish([f"batch/{i}.npz" for i in range(40)])
    directory = p.root / "batch"
    with pytest.raises(DomainFileTooLarge):
        p.files.hydrate(directory, tree=True, max_bytes=1)
    p.store.resolve.assert_not_called()
    paths = p.files.hydrate(directory, tree=True)
    assert [item.read_bytes() for item in paths] == [f"batch/{i}.npz".encode() for i in range(40)]
    assert p.store.resolve.call_count == 1 and p.store.objects.exact.call_count == 40
    paths[-1].write_bytes(b"wrong")
    assert p.files.hydrate(directory, tree=True) == paths
    assert paths[-1].read_bytes() == b"batch/39.npz"
    assert p.store.resolve.call_count == 2 and p.store.objects.exact.call_count == 41
    revision["files"][-1]["sha256"] = "f" * 64
    with pytest.raises(ValueError):
        p.files.hydrate(directory, tree=True)
    assert p.store.resolve.call_count == 3 and p.store.objects.exact.call_count == 41


def test_listing_keeps_only_the_active_revision_and_skips_non_manifests(publication):
    p = publication
    p.publish(["a/manifest.json", "a/not-a-manifest", "b/manifest.json", "d/manifest.json"])
    p.publish(["c/manifest.json"])
    p.publish(["e/other.json"])
    p.rows.sort(key=lambda row: row["path"])
    assert [path.parent.name for path in p.files.manifests("datasets", "manifest.json")] == list("abcd")
    assert p.store.resolve.call_count == 3 and p.store.objects.exact.call_count == 4


@pytest.mark.parametrize("fault", ["duplicate", "size", "project", "revision", "version", "key", "binding"])
def test_bad_member_never_reads_past_budget_or_confirms_a_different_revision(publication, fault):
    p = publication
    manifest = p.publish(["batch/one"])
    item = manifest["files"][0]
    if fault == "duplicate":
        manifest["files"].append(dict(item))
    elif fault == "size":
        item["size_bytes"] += 1
    elif fault == "project":
        manifest["project_id"] = "other"
    elif fault == "revision":
        manifest["revision"] = 2
    elif fault == "version":
        item["version_id"] = "null"
    elif fault == "key":
        item["object_key"] = ""
    else:
        p.rows[0]["file_path"] = "unknown"
    target = p.root / "batch/one"
    with pytest.raises(ValueError):
        p.files.hydrate(target, max_bytes=p.rows[0]["size_bytes"])
    with pytest.raises(ValueError):
        p.files.confirms(target, item["sha256"])
    p.store.objects.exact.assert_not_called()
    p.store.objects.confirm_version.assert_not_called()
    assert not target.exists()
