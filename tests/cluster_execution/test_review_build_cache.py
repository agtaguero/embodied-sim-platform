"""Pinned verbose cache captures and explicit ownership. No live engine."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess

import pytest

from scripts.dev import local_build_inventory as inventory, review_build_cache as review


BASE, CHILD, LEAF, OTHER = (c * 25 for c in "abcd")


def row(key, parent=None, **overrides):
    return {"ID": key, **({"Parent": parent} if parent else {}), "Created at": "2026-12-01 12:00:00.123 +0000 UTC",
            "Mutable": "false", "Reclaimable": "true", "Shared": "false", "Size": "1B",
            "Description": "private command\n\nsecond line", "Usage count": "1", "Type": "regular", **overrides}


def verbose(rows, *, scope=False, age="one hour ago"):
    blocks = []
    for item in rows:
        lines = [f"{name}:\t\t{value}" for name, value in item.items()]
        lines.insert(-1, "Last used:\t" + age)
        blocks.append("\n".join(lines))
    if not scope:
        blocks.append(f"Shared:\t0B\nPrivate:\t{len(rows)}B\nReclaimable:\t{len(rows)}B\nTotal:\t{len(rows)}B")
    return ("\n\n".join(blocks) + "\n").encode()


def snapshot(count):
    managed = inventory.summarize({}, {}, set(), 100, untagged=["sha256:" + "1" * 64], docker_device=1)
    cache = dict(builder="default", image_rows=1, image_rows_sha256="2" * 64, cache_upper_bytes=count,
                 engine_free_bytes=100, scratch_free_bytes=100, same_filesystem=True)
    return dict(managed=managed, cache=cache)


def inputs(rows=None, after=None):
    rows = rows or [row(BASE), row(CHILD, BASE), row(LEAF, CHILD, Mutable="true")]
    selected = rows[1:3]
    files = dict(before=snapshot(len(rows)), full=verbose(rows), scope=verbose(selected, scope=True),
                 targets={r["ID"]: dict(owner="private-observation#1", rec=r) for r in selected})
    if after is not None:
        files.update(after=snapshot(len(after)), after_full=verbose(after, age="two hours ago"))
    return files


def args(tmp_path, files):
    argv = []
    for key, data in files.items():
        path = tmp_path / key
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        path.write_bytes(body)
        argv.extend(["--" + key.replace("_", "-"), str(path), sha256(body).hexdigest()])
    return argv


def check(tmp_path, capsys, files, *extra, code=0):
    assert review.main([*args(tmp_path, files), *extra]) == code
    out = capsys.readouterr().out
    assert "private" not in out and str(tmp_path) not in out
    result = json.loads(out)
    assert result["read_only"] and not result["delete_authorized"]
    assert result["physical_bytes_reclaimable"] is None
    return result


def test_review_and_verify_only_pinned_files(tmp_path, capsys, monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("review must not touch the engine")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(Path, "unlink", refuse)
    before = check(tmp_path, capsys, inputs())
    assert before["decision"] == "reviewed" and before["target_count"] == 2 and not before["blockers"]
    assert before["before"]["cache_upper_bytes"] == 3
    result = check(tmp_path, capsys, inputs(after=[row(BASE)]))
    assert result["decision"] == "verified" and result["after"]["cache_upper_bytes"] == 1
    assert result["changes"]["removed"] == [CHILD, LEAF] and result["image_rows_unchanged"]


@pytest.mark.parametrize("fault,reason", [
    ("shared", "shared"), ("type", "wrong-type"), ("busy", "not-reclaimable"), ("mutable", "mutable-parent"),
    ("child", "retained-child"), ("wrong-owner-record", "target-mismatch"), ("scope", "scope-mismatch"),
    ("foreign", "scope-mismatch"), ("bound", "before-cache-mismatch"), ("keep", "protected-target"),
])
def test_preflight_refuses_ambiguous_or_unsafe_selection(tmp_path, capsys, fault, reason):
    overrides = {"shared": {"Shared": "true"}, "type": {"Type": "exec.cachemount"},
                 "busy": {"Reclaimable": "false"}, "mutable": {"Mutable": "true"}}
    rows = [row(BASE), row(CHILD, BASE, **overrides.get(fault, {})), row(LEAF, CHILD)]
    if fault == "child":
        rows.append(row(OTHER, CHILD))
    files = inputs(rows)
    if fault == "scope":
        files["scope"] = verbose(rows[1:2], scope=True)
    if fault == "foreign":
        files["scope"] = verbose(rows, scope=True)
    if fault == "bound":
        files["before"]["cache"]["cache_upper_bytes"] += 1
    if fault == "wrong-owner-record":
        files["targets"][CHILD]["rec"]["Usage count"] = "4"
    extra = ["--keep", LEAF] if fault == "keep" else []
    result = check(tmp_path, capsys, files, *extra, code=1)
    assert result["decision"] == "hold" and reason in result["blockers"]


@pytest.mark.parametrize("after,field,expected", [
    ([row(BASE), row(CHILD, BASE), row(LEAF, CHILD, Mutable="true")], "unremoved", [CHILD, LEAF]),
    ([row(BASE), row(CHILD, BASE)], "unremoved", [CHILD]),
    ([row(OTHER)], "extra", [BASE]),
    ([], "extra", [BASE]),
    ([row(BASE), row(OTHER)], "new", [OTHER]),
    ([row(BASE, **{"Usage count": "2"})], "changed", [BASE]),
])
def test_noop_partial_or_external_changes_do_not_verify(tmp_path, capsys, after, field, expected):
    result = check(tmp_path, capsys, inputs(after=after), code=1)
    assert result["decision"] == "hold" and result["changes"][field] == expected


@pytest.mark.parametrize("key,value", [("builder", "other"), ("image_rows_sha256", "f" * 64),
                                       ("image_rows", 2), ("cache_upper_bytes", 80)])
def test_inventory_or_summary_drift_blocks_completion(tmp_path, capsys, key, value):
    files = inputs(after=[row(BASE)])
    files["after"]["cache"][key] = value
    assert check(tmp_path, capsys, files, code=1)["blockers"]


def test_changed_engine_device_or_configuration_cannot_be_hidden_by_stable_tags(tmp_path, capsys):
    files = inputs(after=[row(BASE)])
    files["after"]["managed"].update(docker_device=2, engine_ids=["sha256:" + "3" * 64])
    result = check(tmp_path, capsys, files, code=1)
    assert result["image_rows_unchanged"] and result["blockers"] == ["engine-inventory-changed"]


@pytest.mark.parametrize("fault", [
    "unknown-field", "duplicate", "unmapped", "cycle", "missing-summary", "bad-size", "ambiguous-description",
    "bad-owner", "empty", "bad-pin", "link", "oversized", "partial", "duplicate-json",
])
def test_invalid_or_unbound_input_is_rejected(tmp_path, capsys, fault):
    files = inputs()
    if fault == "unknown-field":
        files["full"] = files["full"].replace(b"Size:", b"Unknown:\ttrue\nSize:", 1)
    elif fault == "duplicate":
        files["full"] = verbose([row(BASE), row(BASE)])
    elif fault in ("cycle", "unmapped"):
        files["full"] = verbose([row(BASE, CHILD), row(CHILD, BASE if fault == "cycle" else OTHER)])
    elif fault == "missing-summary":
        files["full"] = files["scope"]
    elif fault == "bad-size":
        files["full"] = files["full"].replace(b"1B", b"-1B")
    elif fault == "ambiguous-description":
        files["full"] = files["full"].replace(b"second line", b"Shared:\ttrue")
    elif fault == "bad-owner":
        files["targets"][LEAF]["owner"] = " "
    elif fault == "empty":
        files["targets"] = {}
    elif fault == "partial":
        files["after"] = snapshot(1)
    elif fault == "duplicate-json":
        files["targets"] = b'{"duplicate":0,"duplicate":1}'
    elif fault == "oversized":
        files["full"] = files["full"].replace(b"private command", b"x" * (8 * 1024**2), 1)
    argv = args(tmp_path, files)
    if fault == "bad-pin":
        argv[-1] = "0" * 64
    elif fault == "link":
        path = tmp_path / "full"
        path.symlink_to(path.rename(tmp_path / "elsewhere"))
    with pytest.raises(SystemExit, match="2"):
        review.main(argv)
    capture = capsys.readouterr()
    assert not capture.out
    if fault == "unknown-field":
        assert "Unsupported Buildx field Unknown at record 1" in capture.err
