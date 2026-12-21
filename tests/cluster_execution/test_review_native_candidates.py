"""Exercise the local native test inventory without accessing an engine."""

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from scripts.dev import review_native_candidates as review


COMMIT = "a" * 40
OLD, BASE, DANGLING, ONE, TWO = ["sha256:" + c * 64 for c in "bcdef"]


def pin(path, value):
    raw = json.dumps(value).encode()
    path.write_bytes(raw)
    return str(path), sha256(raw).hexdigest()


def sample(rows, used):
    content = "\n".join(sorted(rows)) + "\n"
    return dict(builder="default", same_filesystem=True, image_rows=len(rows),
                image_rows_sha256=sha256(content.encode()).hexdigest(), cache_upper_bytes=used,
                engine_free_bytes=5000 - used, scratch_free_bytes=5000 - used)


@pytest.fixture
def batch(tmp_path, monkeypatch):
    # An old test of the same build commit, a base, a second base tag and a dangling ID all need protection.
    old = "sim-platform-build/bench-robocasa:build-20261221-gaaaaaaaaaaaa-111111111111"
    tags = {old: OLD, "base:py": BASE, "base:alias": BASE}
    rows = [key + "|" + tag.replace(":", "|") for tag, key in tags.items()] + [DANGLING + "|<none>|<none>"]
    metadata = dict(size=90, platform="linux/amd64", user="1000:1000", revision=COMMIT)
    objects = {OLD: metadata}

    def state():
        return review.inventory.summarize(tags, objects, set(), 4000, untagged=[DANGLING], docker_device=42)

    data = SimpleNamespace(root=tmp_path, before=state(), cache=sample(rows, 30), records=[], rows=rows,
                           locked=False, calls=0, builder="default", cache_bytes=127)
    for n, (role, ident) in enumerate([("bench-libero", ONE), ("policy-octo", TWO)], start=2):
        label = "build-20261221-gaaaaaaaaaaaa-" + str(n) * 12
        tag = "sim-platform-build/" + role + ":" + label
        start = sample(rows, 22 * n)
        tags[tag], objects[ident] = ident, metadata
        rows.append(ident + "|sim-platform-build/" + role + "|" + label)
        data.records.append(dict(schema="sim-platform-native-candidate.v1", role=role, target=review.native.TARGETS[role],
                                 source_commit=COMMIT, local_tag=tag, local_id=ident, before=start, after=sample(rows, 23 * n),
                                 review_sha256=str(n) * 64, limits_sha256="5" * 64, peak_bytes=100,
                                 cache_limit_bytes=250, loaded=True, release_eligible=False))
    data.live = state()

    @contextmanager
    def serial(path):
        assert path == tmp_path and not data.locked
        data.locked = True
        try:
            yield
        finally:
            data.locked = False

    def snapshot():
        assert data.locked
        data.calls += 1
        return dict(deepcopy(data.live), docker_free_bytes=4000 - data.calls)

    def docker(*args):
        assert data.locked
        if args == ("image", "ls", "-a", "--no-trunc", "--format", "{{.ID}}|{{.Repository}}|{{.Tag}}"):
            return list(reversed(data.rows))
        if args == ("info", "--format", "{{.DockerRootDir}}"):
            return [str(tmp_path)]
        if args == ("buildx", "du", "--builder", data.builder):
            return [f"Total: {data.cache_bytes}B"]
        pytest.fail(f"Unexpected engine operation {args}")

    monkeypatch.setattr(review.staged, "serial", serial)
    monkeypatch.setattr(review.staged.build, "git", lambda *args: COMMIT + " 2026-12-21")
    monkeypatch.setattr(review.inventory, "snapshot", snapshot)
    monkeypatch.setattr(review.inventory, "docker", docker)
    monkeypatch.setattr(review.inventory.offline_docker, "current_builder", lambda: data.builder)
    return data


def arguments(batch):
    args = ["--before", *pin(batch.root / "inventory.json", batch.before),
            "--before-cache", *pin(batch.root / "cache.json", batch.cache),
            "--commit", COMMIT, "--scratch-directory", str(batch.root)]
    for i, record in enumerate(batch.records):
        folder = batch.root / str(i)
        folder.mkdir(exist_ok=True)
        args.extend(["--verified", *pin(folder / "verified.json", record)])
    return args


def reject(batch, capsys, match=None):
    with pytest.raises(SystemExit) as error:
        review.main(arguments(batch))
    assert error.value.code == 2 and not batch.locked
    output = capsys.readouterr()
    assert not output.out and (not match or match in output.err)


def test_read_only_scope_excludes_every_original_id_and_tolerates_space_changes(batch, capsys):
    review.main(arguments(batch))
    result = json.loads(capsys.readouterr().out)
    assert [item["local_id"] for item in result["candidates"]] == [ONE, TWO]
    assert result["read_only"] and result["engine_id_count"] == 5 and result["image_rows"] == 6
    assert not any(result[key] for key in ("deletion_authorized", "release_eligible", "external_references_checked"))
    assert batch.calls == 2 and not batch.locked


def test_single_verified_load_after_an_earlier_pair_has_its_own_baseline(batch, capsys):
    # The first candidate now belongs to the baseline even though its commit and checks match.
    first = batch.records.pop(0)
    batch.before = deepcopy(batch.live)
    for key in ("ids", "tags"):
        batch.before[key] -= 1
    batch.before["logical_bytes"] -= batch.before["objects"].pop(TWO)["size"]
    batch.before["engine_ids"].remove(TWO)
    batch.before["roles"].pop("policy-octo")
    batch.cache = first["after"]
    review.main(arguments(batch))
    result = json.loads(capsys.readouterr().out)
    assert [item["local_id"] for item in result["candidates"]] == [TWO]
    batch.records.insert(0, first)
    reject(batch, capsys, "pre-existing")


@pytest.mark.parametrize("field,value", [
    ("schema", "sim-platform-local-image.v1"), ("source_commit", "b" * 40), ("loaded", False),
    ("release_eligible", True), ("local_id", OLD), ("local_id", DANGLING), ("local_id", BASE), ("local_id", ONE),
    ("role", "bench-robocasa"), ("target", "other"), ("local_tag", "sim-platform-build/policy-octo:old"),
    ("limits_sha256", "5" * 63), ("review_sha256", "0" * 64), ("peak_bytes", True), ("cache_limit_bytes", 99),
])
def test_reject_unverified_or_historical_loads_before_engine_access(batch, capsys, field, value):
    batch.records[1][field] = value
    reject(batch, capsys)
    assert batch.calls == 0


@pytest.mark.parametrize("fault", ["reordered", "missing", "request", "same-role", "extra-field", "row-count",
                                    "builder", "baseline", "middle", "live", "omitted-final"])
def test_reconstruct_every_intermediate_inventory(batch, capsys, fault):
    first, second = batch.records
    if fault == "reordered":
        batch.records.reverse()
    elif fault == "missing":
        batch.records.pop(0)
    elif fault == "request":
        for key in ("loaded", "local_id", "after"):
            first.pop(key)
    elif fault == "same-role":
        second.update(role=first["role"], target=first["target"])
    elif fault == "extra-field":
        first["build_check"] = {}
    elif fault == "row-count":
        second["after"]["image_rows"] += 1
    elif fault == "builder":
        batch.builder = "alternate"
    elif fault == "baseline":
        batch.cache["image_rows_sha256"] = first["before"]["image_rows_sha256"] = "0" * 64
    elif fault == "middle":
        first["after"]["image_rows_sha256"] = second["before"]["image_rows_sha256"] = "0" * 64
    elif fault == "live":
        batch.rows[1] = BASE + "|base|drift"
        second["after"] = sample(batch.rows, 80)
    else:
        batch.records.pop()
    reject(batch, capsys)


@pytest.mark.parametrize("change", [
    {"container": True}, {"other_aliases": 1}, {"expected_metadata": False}, {"size": 101},
    {"revision": "a" * 12 + "b" * 28}, {"tags": ["sim-platform-build/other:build-20261221-gaaaaaaaaaaaa-333333333333"]},
])
def test_live_candidate_metadata_must_match(batch, capsys, change):
    batch.live["objects"][TWO].update(change)
    if "size" in change:
        batch.live["logical_bytes"] += 11
    reject(batch, capsys)


@pytest.mark.parametrize("fault", ["device", "old-reference", "new-untagged", "missing-base", "missing-before",
                                    "wrong-roles", "new-alias"])
def test_reject_unrelated_inventory_changes(batch, capsys, fault):
    if fault == "device":
        batch.live["docker_device"] += 1
    elif fault == "old-reference":
        batch.live["objects"][OLD]["container"] = True
    elif fault == "new-untagged":
        batch.live["engine_ids"].insert(0, "sha256:" + "0" * 64)
    elif fault == "missing-base":
        batch.live["engine_ids"].remove(BASE)
    elif fault == "missing-before":
        batch.before["engine_ids"].remove(DANGLING)
    elif fault == "wrong-roles":
        batch.before["roles"].clear()
    else:
        batch.rows[1] = ONE + "|base|py"
        batch.live["objects"][ONE]["other_aliases"] = 1
        batch.records[-1]["after"] = sample(batch.rows, 80)
    reject(batch, capsys)


def test_second_inventory_read_detects_new_container(batch, capsys, monkeypatch):
    original = review.inventory.snapshot

    def snapshot():
        state = original()
        if batch.calls == 2:
            state["objects"][TWO]["container"] = True
        return state

    monkeypatch.setattr(review.inventory, "snapshot", snapshot)
    reject(batch, capsys, "Live image inventory changed")


@pytest.mark.parametrize("name", ["inventory.json", "cache.json", "1/verified.json"])
def test_edited_inputs_fail_their_independent_digest_before_engine_access(batch, capsys, name):
    args = arguments(batch)
    (batch.root / name).write_bytes(b"{}")
    with pytest.raises(SystemExit):
        review.main(args)
    assert "Receipt changed" in capsys.readouterr().err and batch.calls == 0
