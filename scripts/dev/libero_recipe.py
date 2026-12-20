"""Prepare a non-enrolled LIBERO image proposal. Never import its runtime or fetch tools."""

from hashlib import sha256
import json
import stat
from zipfile import ZipFile

if __package__:
    from . import check_libero_materials as materials, evaluation_sources, libero_abi
    from .ingest_image_materials import wheel_tags
else:
    import check_libero_materials as materials
    import evaluation_sources
    import libero_abi
    from ingest_image_materials import wheel_tags


LOCK = materials.LOCK.parent / "image-inputs/evaluation.json"
SYSTEM = LOCK.parents[2] / "maniskill/debian-bookworm-amd64.lock.json"
ROLE = "bench-libero"
PYTHON = "/app/.runtimes/python/worker/bin/python3.10"


def media(store, pin):
    name = pin["filename"]
    if (set(pin) != {"filename", "sha256", "member", "size", "executable_sha256"}
            or name != "imageio_ffmpeg-0.6.0-py3-none-manylinux2014_x86_64.whl"
            or store.wheels.get(name) != pin["sha256"]
            or pin["member"] != "imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v7.0.2"
            or type(pin["size"]) is not int or not 0 < pin["size"] <= 128 * 1024**2):
        raise ValueError("Missing or incompatible separate FFmpeg distribution")
    path = store.blob(pin["sha256"])
    with path.open("rb") as stream:
        if materials.build.copy_digest(stream) != pin["sha256"]:
            raise ValueError("Media wheel digest mismatch")
        stream.seek(0)
        wheel_tags(name, stream)
        stream.seek(0)
        with ZipFile(stream) as wheel:
            candidates = [m for m in wheel.infolist() if m.filename.startswith("imageio_ffmpeg/binaries/ffmpeg-")]
            if len(candidates) != 1:
                raise ValueError("Expected exactly one FFmpeg executable")
            member, = candidates
            mode = member.external_attr >> 16
            if (member.orig_filename != pin["member"] or member.file_size != pin["size"]
                    or not stat.S_ISREG(mode) or not mode & stat.S_IXOTH):
                raise ValueError("Invalid non-root media executable")
            with wheel.open(member) as content:
                if materials.build.copy_digest(content) != pin["executable_sha256"]:
                    raise ValueError("Media executable digest mismatch")


def _platform(store, read, inputs, media_pin):
    """Follow the actual native Docker stages, independently of the simulator's requirements."""
    build = materials.build
    locks = build.ROOT / "config/requirements"
    groups = build.platform_groups(lambda name: read(locks / name), "native")
    verify = inputs["payloads_checked"]
    known = {(row["filename"], row["sha256"]) for row in inputs["wheels"].values()}
    platform_media = (media_pin["filename"], media_pin["sha256"])
    output, shared = {}, set()
    for group, lines in groups.items():
        matches = {}
        for spec, allowed, names in build.wheel_matches(lines, store.wheels, "3.10"):
            hits = {name: store.wheels[name] for name in names if store.wheels[name] in allowed}
            if not hits:
                raise ValueError("Missing native platform wheel for " + spec)
            for name, digest in hits.items():
                identity = (name, digest)
                if identity == platform_media:
                    continue  # media() checked the distribution and its executable in this same review.
                if identity in known:
                    shared.add(identity)
                elif verify and not materials.available(store, name, digest, True):
                    raise ValueError("Native platform wheel disappeared: " + name)
            matches[spec] = hits
        if group == "runtime" and matches.get("imageio-ffmpeg==0.6.0") != {platform_media[0]: platform_media[1]}:
            raise ValueError("The native platform must supply the selected FFmpeg distribution")
        output[group] = {"packages": len(lines), "lock_sha256": sha256(build.group_lock(lines)).hexdigest(),
                         "matches": matches}
    return {"platform_groups": output, "platform_shared_with_evaluator": len(shared),
            "platform_payloads_checked": verify}


def inspect(store, read, inputs):
    raw = read(LOCK)
    spec = json.loads(raw)
    if (set(spec) != {"schema", "role", "entrypoint", "base_image", "runtime_python_image",
                      "python_version", "system_packages", "media_tool"}
            or spec["schema"] != "sim-platform-libero-image-inputs.v1" or spec["role"] != ROLE
            or spec["entrypoint"] != ["python", "-m", "local_platform.libero_execution.paired"]
            or spec["python_version"] != "3.10.12" or spec["base_image"] == spec["runtime_python_image"]):
        raise ValueError("Wrong LIBERO image or paired entrypoint")
    build = materials.build
    for key in ("base_image", "runtime_python_image"):
        build.pinned(spec[key])
    system = spec["system_packages"]
    replay = json.loads(read(materials.LOCK.with_name("generation-image-build.json")))
    if spec["base_image"] != replay["base_image"]:
        raise ValueError("LIBERO interpreter base differs from the locked replay build")
    if system["lock"] != "../maniskill/debian-bookworm-amd64.lock.json" or system != replay["system_packages"]:
        raise ValueError("Wrong system lock")
    if (spec["base_image"], system["lock_sha256"]) != (libero_abi.BASE, libero_abi.SYSTEM):
        raise ValueError("Remeasure EGL runtime ABI for the selected base and system packages")
    debs = read(SYSTEM)
    rows = list(build.system_requirements(debs))
    required = {"git", "libegl1", "libegl-mesa0", "libgl1", "libgl1-mesa-dri", "libgomp1"}
    if (sha256(debs).hexdigest() != system["lock_sha256"] or not required <= {row["name"] for row in rows}
            or any(row["sha256"] not in store.debs for row in rows)):
        raise ValueError("Missing or changed system libraries")
    if "imageio-ffmpeg==0.5.1" not in inputs["wheels"]:
        raise ValueError("The simulator must retain its own FFmpeg requirement")

    def source_file(key):
        return read(build.ROOT / key)

    source, = evaluation_sources.selection(source_file, ROLE)
    record, _ = build.native_source_record(source, source_file)
    if (source["name"] != source["destination"] or record["commit"] != inputs["source_revision"]
            or (source["checkout"], record["commit"]) not in store.packs
            or not {"setup.py", "libero/lifelong", "libero/libero/envs"} <= set(source["paths"])):
        raise ValueError("Missing LIBERO editable checkout or evaluation files")
    media(store, spec["media_tool"])
    return {"spec": spec, "sources": [source], "lock_sha256": sha256(raw).hexdigest(),
            **_platform(store, read, inputs, spec["media_tool"]),
            "indexed_system_packages": len(rows), "media_payload_checked": True,
            "checkout_payload_checked": False, "system_payloads_checked": False,
            "base_images_checked": False, "enrolled": False}


def verify_archive(store, read, image, revision, bases, limit, reserve):
    """Recheck the selected sources, system packages and OCI layers without using Docker."""
    from . import check_candidate_sources as checkout, offline_oci

    build = materials.build
    raw = read(SYSTEM)
    if sha256(raw).hexdigest() != image["spec"]["system_packages"]["lock_sha256"]:
        raise ValueError("System package lock changed during review")
    packages = build.system_requirements(raw)
    for row in packages:
        pin = row["sha256"]
        if pin not in store.debs:
            raise ValueError("Missing registered Debian package")
        path = store.blob(pin)
        with path.open("rb") as stream:
            if path.stat().st_size != row["size"] or build.copy_digest(stream) != pin:
                raise ValueError("Debian package differs from its registered identity")
    images = {}
    for field in ("base_image", "runtime_python_image"):
        reference = image["spec"][field]
        if reference not in bases:
            raise ValueError("Missing pinned LIBERO base image")
        images[field] = offline_oci.inspect_base(store.root, reference, bases[reference], max_tar_bytes=limit)

    def source_file(path):
        return read(build.ROOT / path)

    proof, pending = checkout.stage(image["sources"], ROLE, source_file, store, store.scratch, reserve)
    if pending or proof["revisions"] != {"libero-source": revision}:
        raise ValueError("Expected the registered LIBERO checkout from the pinned catalog")
    return {**image, "system_payloads_checked": True, "system_bytes": sum(p["size"] for p in packages),
            "base_images_checked": True, "base_images": images, "checkout_payload_checked": True,
            "checkout": proof}


def proposal(image, lock):
    spec = image["spec"]
    media_lock = ("imageio-ffmpeg==0.6.0 --hash=sha256:" + spec["media_tool"]["sha256"] + "\n").encode()
    # Two environments in the same simulator image. No extra service or GPU allocation.
    simulator = dict(name="libero", python=PYTHON, version="3.10", pytorch_channel="cpu",
                     lock="proposed.lock", lock_sha256=sha256(lock).hexdigest(),
                     imports=["h5py", "numpy", "torch", "torchvision", "mujoco", "grpc", "google.protobuf"],
                     editable_source=evaluation_sources.editable_project("libero-source"))
    tool = dict(name="libero-media", python=PYTHON, version="3.10", imports=["imageio_ffmpeg"],
                lock="media.lock", lock_sha256=sha256(media_lock).hexdigest(), install_ffmpeg_tool=True)
    recipe = {k: spec[k] for k in ("base_image", "runtime_python_image", "system_packages")}
    recipe.update(schema="sim-platform-runtime-build.v1", runtimes=[simulator, tool], sources=image["sources"])
    return {"media.lock": media_lock, "candidate-image-build.json": (json.dumps(recipe, indent=2) + "\n").encode()}
