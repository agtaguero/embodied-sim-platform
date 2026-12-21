"""A transfer estimate must stay bound to the actual release and catalog, even across roles."""

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.dev import plan_candidate_materials as plan


ROOT = "https://files.pythonhosted.org/packages/00/11/" + "2" * 60 + "/"
A, B = "policy-octo", "bench-robocasa"


def listing(name="sample-1-py3-none-any.whl", pin="a" * 64, **extra):
    return {"filename": name, "url": ROOT + name, "sha256": pin, "bytes": 21, "indexed_size": True,
            "yanked": False, "requires_python": ">=3.10.12", "index_sha256": "4" * 64, **extra}


def index(*rows):
    raw = json.dumps({"schema": "sim-platform-release-inventory.v1", "files": rows}).encode()
    return plan.index_files(raw, sha256(raw).hexdigest())


def test_counts_each_object_once_and_reports_selected_role_costs_without_granting_approval():
    sample = listing()
    extra = listing("other-1-cp311-cp311-manylinux_2_28_x86_64.whl", "b" * 64, indexed_size=False)
    needs = {sample["sha256"]: {A: ("sample", "1", "3.10", {}), B: ("sample", "1", "3.11", {})},
             extra["sha256"]: {B: ("other", "1", "3.11", {})}}
    holds = {A: [{"name": "jaxlib", "reason": "missing-digest"}], B: []}
    stock = index(sample, extra)
    result = plan.summarize(needs, holds, stock)
    assert (result["distinct_files"], result["role_file_count"]) == (2, 3)
    assert (result["distinct_bytes"], result["unshared_bytes"], result["bytes_without_index_size"]) == (42, 63, 21)
    assert result["roles"][A]["exclusive_bytes"] == 0 and result["roles"][A]["unresolved"] == holds[A]
    assert result["roles"][B]["exclusive_bytes"] == 21 and result["roles"][B]["standalone_bytes"] == 42
    assert not result["built"] and not result["download_authorized"] and not result["payloads_verified"]
    # If the shared object is admitted later, the original listing remains usable and is not counted twice.
    del needs[sample["sha256"]]
    next_plan = plan.summarize(needs, holds, stock)
    assert next_plan["distinct_bytes"] == 21 and next_plan["roles"][A]["files"] == 0
    assert plan.summarize(needs, holds)["distinct_bytes"] is None
    with pytest.raises(ValueError, match="Missing release"):
        plan.summarize(needs, holds, index(sample))


@pytest.mark.parametrize("row", [
    listing(url="https://other.example/unsigned.whl"), listing(url=ROOT + "other.whl"),
    listing(url=ROOT + "sample-1-py3-none-any.whl?query"), listing(yanked=True),
    listing(requires_python=">=3.10.13"), listing("sample-1-cp311-cp311-manylinux_2_28_x86_64.whl"),
    listing("sample-1-py3-none-manylinux_2_37_x86_64.whl"), listing("sample-2-py3-none-any.whl"),
    listing("sample-1.tar.gz"), listing("other-1-py3-none-any.whl"),
])
def test_listing_must_fit_every_consumer(row):
    needs = {row["sha256"]: {B: ("sample", "1", "3.11", {}), A: ("sample", "1", "3.10", {})}}
    with pytest.raises(ValueError):
        plan.summarize(needs, {A: [], B: []}, index(row))


def test_pinned_inventory_identity_and_repeated_keys_are_checked_before_selection():
    with pytest.raises(ValueError, match="checksum"):
        plan.index_files(b"{}", "1" * 64)
    raw = b'{"schema":"sim-platform-release-inventory.v1","files":[],"files":[]}'
    with pytest.raises(ValueError, match="Duplicate"):
        plan.index_files(raw, sha256(raw).hexdigest())
    for rows in ((listing(), listing(pin="b" * 64)), (listing(), listing("different-1.tar.gz")),
                 (listing(yanked=None),), (listing(indexed_size=1),), (listing(requires_python=False),),
                 (listing(index_sha256="unknown"),), (listing(bytes=True),)):
        with pytest.raises(ValueError):
            index(*rows)


def test_upstream_source_sizes_and_urls_take_precedence_over_estimates():
    item = listing("sample-1.tar.gz")
    fields = {k: item[k] for k in ("filename", "url", "bytes")}
    needs = {item["sha256"]: {A: ("sample", "1", "3.10", fields)}}
    assert plan.summarize(needs, {A: []}, index(item))["distinct_bytes"] == 21
    for field in ({"bytes": 20}, {"url": item["url"].replace("/00/", "/22/")}):
        with pytest.raises(ValueError, match="Incompatible"):
            plan.summarize(needs, {A: []}, index({**item, **field}))


@pytest.mark.parametrize("name,version,prefix", [
    ("isaacsim-app", "5.1.0.0", "https://pypi.nvidia.com/isaacsim-app/"),
    ("torch", "2.7.0+cu128", "https://download-r2.pytorch.org/whl/cu128/"),
])
def test_vendor_wheel_requires_reviewed_source_even_when_name_matches(name, version, prefix):
    filename = f"{name.replace('-', '_')}-{version}-cp311-none-manylinux_2_35_x86_64.whl"
    row = listing(filename, url=prefix + filename.replace("+", "%2B"), indexed_size=False)
    needs = {row["sha256"]: {B: (name, version, "3.11", {})}}
    assert plan.summarize(needs, {B: []}, index(row))["bytes_without_index_size"] == 21
    with pytest.raises(ValueError, match="URL"):
        plan.summarize(needs, {B: []}, index(listing(filename)))


def test_cli_rejects_unpaired_digest_before_opening_catalog():
    args = ["--material-catalog", "unused", "--catalog-sha256", "a" * 64]
    for option in ("--release-inventory", "--inventory-sha256"):
        with pytest.raises(SystemExit) as exc:
            plan.main(args + [option, "unused"])
        assert exc.value.code == 2


def test_checked_in_inventory_preserves_unresolved_files_and_shared_pins():
    store = SimpleNamespace(wheels={}, sdists={})
    needs, holds = plan.collect(store, Path.read_bytes, list(plan.wheels.INVENTORIES), None)
    result = plan.summarize(needs, holds)
    assert result["role_file_count"] == 895 + 10 and result["distinct_files"] < result["role_file_count"]
    for role, package in ((A, "jaxlib"), ("bench-robodojo", "triton")):
        assert not holds[role]
        matches = [p for p in needs.values() if role in p and p[role][0] == package]
        (pins,) = matches
        expected = pins[role][3]
        item = {**expected, "requires_python": None, "yanked": False}
        plan.check_file(item, pins)
        with pytest.raises(ValueError):
            plan.check_file({**item, "bytes": item["bytes"] + 1}, pins)
        with pytest.raises(ValueError):
            plan.check_file({**item, "url": "https://example.invalid/" + item["filename"]}, pins)
    with pytest.raises(ValueError, match="repack"):
        plan.collect(store, Path.read_bytes, [plan.openpi.FORK_ROLE], None)


def test_openpi_counts_reference_only_and_preserves_git_hold(monkeypatch):
    base, fork = plan.openpi.BASE_ROLE, plan.openpi.FORK_ROLE
    common = {**listing(), "version": "1"}
    extra = {**listing("other-1-py3-none-any.whl", pin="b" * 64), "version": "1"}

    def check(store, *, read, fork_digest):
        assert fork_digest == "c" * 64
        return {"lerobot": {"revision": "0" * 40, "pack_present": False},
                "distributions": {"sample": common, "other": extra},
                "candidates": {"base": {"missing": ["sample"]},
                               "robocasa_reference": {"missing": ["sample", "other"]},
                               "robocasa_upstream": {"missing": ["different"]}}}

    monkeypatch.setattr(plan.openpi, "check", check)
    needs, holds = plan.collect(None, None, [base, fork], "c" * 64)
    result = plan.summarize(needs, holds, index(common, extra))
    assert result["roles"][base]["standalone_bytes"] == 21
    assert result["roles"][fork]["standalone_bytes"] == result["distinct_bytes"] == 42
    assert all(holds[r][0]["reason"] == "missing-git-source" for r in (base, fork))
