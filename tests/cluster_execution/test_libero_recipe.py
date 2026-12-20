"""Inspect real declaration formats using isolated media fixtures. Never execute a wheel."""

from hashlib import sha256
import json
import stat
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import pytest

from scripts.dev import libero_recipe as proposal


build = proposal.materials.build
SPECS = proposal.LOCK.parents[2]
SYSTEM = SPECS / "maniskill/debian-bookworm-amd64.lock.json"
SELECTION = proposal.LOCK.with_name("sources.lock.json")
SOURCE = SPECS / "libero/source.json"


def media_fixture(path, pin, *, mode=stat.S_IFREG | 0o755, extra=False):
    data = b"simulated media binary"
    exe = ZipInfo(pin["member"])
    exe.external_attr = mode << 16
    with ZipFile(path, "w") as out:
        out.writestr(exe, data)
        if extra:
            out.writestr(exe.filename + "-old", b"second")
    pin.update(sha256=sha256(path.read_bytes()).hexdigest(), executable_sha256=sha256(data).hexdigest(), size=len(data))


def inputs(tmp_path, *, extra=False, mode=None):
    image = json.loads(proposal.LOCK.read_bytes())
    pin = image["media_tool"]
    wheel = tmp_path / pin["filename"]
    media_fixture(wheel, pin, extra=extra, **({} if mode is None else {"mode": mode}))
    revision = json.loads(SOURCE.read_bytes())["revision"]
    store = SimpleNamespace(
        wheels={pin["filename"]: pin["sha256"]}, blob=lambda digest: wheel,
        packs={("libero-source", revision)}, debs={p["sha256"] for p in build.system_requirements(SYSTEM.read_bytes())},
    )
    docs = {proposal.LOCK: image, SELECTION: json.loads(SELECTION.read_bytes())}
    current = {"source_revision": revision, "wheels": {"imageio-ffmpeg==0.5.1": {}}}

    def read(path):
        return json.dumps(docs[path]).encode() if path in docs else path.read_bytes()

    return docs, store, read, current


def test_draft_reads_both_native_locks_without_overwriting_simulator(tmp_path):
    docs, store, read, current = inputs(tmp_path)
    image = proposal.inspect(store, read, current)
    assert image["indexed_system_packages"] == len(store.debs)
    assert image["media_payload_checked"]
    assert not any(image[k] for k in ("checkout_payload_checked", "system_payloads_checked", "base_images_checked",
                                      "enrolled"))
    lock = ("imageio-ffmpeg==0.5.1 --hash=sha256:" + "1" * 64 + "\n").encode()
    folder = tmp_path / "libero"
    folder.mkdir()
    for name, data in {**proposal.proposal(image, lock), "proposed.lock": lock}.items():
        (folder / name).write_bytes(data)
    descriptor = folder / "candidate-image-build.json"
    spec = json.loads(descriptor.read_bytes())
    assert spec["sources"] == docs[SELECTION]["sources"]
    sim, tool = spec["runtimes"]
    assert sim["name"] == "libero" and not sim.get("install_ffmpeg_tool")
    assert sim["editable_source"]["directory"] == "libero-source"
    assert tool["name"] != sim["name"] and tool["install_ffmpeg_tool"]
    for entry, version in ((sim, "0.5.1"), (tool, "0.6.0")):
        raw = build.recipe_lock(descriptor, entry["lock"])
        assert sha256(raw).hexdigest() == entry["lock_sha256"]
        assert raw.startswith(("imageio-ffmpeg==" + version + " ").encode())
        assert len(build.locked_wheel_requirements(raw)) == 1
    assert build.recipe_lock(descriptor, sim["lock"]) == lock
    assert docs[proposal.LOCK]["media_tool"]["sha256"].encode() in build.recipe_lock(descriptor, tool["lock"])


@pytest.mark.parametrize("case", [
    "role", "entrypoint", "version", "base", "runtime", "system", "system-identity", "missing-deb",
    "pack", "revision", "source", "partial", "assets", "alias", "unlocked", "tool", "member", "size",
    "payload", "archive", "mode", "symlink", "duplicate", "redirect", "download",
])
def test_bad_inputs_cannot_enter_an_image_draft(tmp_path, case):
    mode = {"mode": stat.S_IFREG | 0o644, "symlink": stat.S_IFLNK | 0o777}.get(case)
    docs, store, read, current = inputs(tmp_path, mode=mode, extra=case == "duplicate")
    spec = docs[proposal.LOCK]
    pin = spec["media_tool"]
    source, = docs[SELECTION]["sources"]
    if case == "missing-deb":
        store.debs.pop()
    elif case == "pack":
        store.packs.clear()
    elif case == "revision":
        current["source_revision"] = "a" * 40
        store.packs.add(("libero-source", current["source_revision"]))
    elif case == "partial":
        source["paths"].remove("setup.py")
    elif case == "assets":
        source["paths"] = sorted(source["paths"] + ["libero/libero/assets"])
    elif case == "unlocked":
        current["wheels"].clear()
    elif case == "archive":
        store.blob(pin["sha256"]).write_bytes(b"bad")
    elif case not in {"mode", "symlink", "duplicate"}:
        obj, key, value = {
            "role": (spec, "role", "replay-libero-cpu"),
            "redirect": (spec, "target", "native"),
            "download": (pin, "url", "https://example.invalid/other"),
            "entrypoint": (spec, "entrypoint", ["python", "-m", "local_platform.cluster_pod"]),
            "version": (spec, "python_version", "3.10.22"),
            "base": (spec, "base_image", "python@sha256:" + "7" * 64),
            "runtime": (spec, "runtime_python_image", "python:latest"),
            "system": (spec["system_packages"], "lock", "/tmp/another.json"),
            "system-identity": (spec["system_packages"], "lock_sha256", "0" * 64),
            "alias": (source, "name", "replay-source"),
            "source": (source, "checkout", "libero-other"),
            "tool": (pin, "filename", "another.whl"),
            "member": (pin, "member", "imageio_ffmpeg/binaries/ffmpeg-other"),
            "size": (pin, "size", pin["size"] + 1),
            "payload": (pin, "executable_sha256", "0" * 64),
        }[case]
        obj[key] = value
    with pytest.raises(ValueError):
        proposal.inspect(store, read, current)
