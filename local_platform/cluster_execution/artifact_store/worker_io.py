"""Worker-side transfers. The Pod receives capabilities for one frozen input or declared output."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ..artifacts import MAX_FILES, OBJECT_SCHEMA, bundle_inputs, digest, ordinary, relative, file_identity
from ..models import MAX_DOCUMENT_BYTES, validate_envelope
from .storage import MIB


class TransferUnavailable(OSError):
    pass


def transfer_request(request, *, timeout=20):
    try:
        return urlopen(request, timeout=timeout)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code in {403, 408, 429, 500, 502, 503, 504}:
            raise TransferUnavailable(f"Object transport returned HTTP {code}") from None
        raise ValueError(f"Object transport returned HTTP {code}") from None
    except (URLError, ConnectionError, TimeoutError):
        raise TransferUnavailable("Object transport did not acknowledge the request") from None


def receive_file(row, target, deadline, meter=None):
    checksum = hashlib.sha256()
    rate = os.environ.get("SIM_PLATFORM_STAGE_MIB_PER_SECOND")
    if rate is not None and (not rate.isascii() or not rate.isdecimal() or int(rate) < 1):
        raise ValueError("Input staging bandwidth must be a positive whole number of MiB/s")
    bytes_per_second = int(rate) * MIB if rate is not None else None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Startup deadline expired during input staging")
    with closing(transfer_request(Request(row["url"], method="GET"), timeout=min(20, remaining))) as response:
        if (
            response.headers.get("x-amz-version-id") != row["version_id"]
            or int(response.headers["Content-Length"]) != row["size_bytes"]
        ):
            raise ValueError("Input download returned a different immutable version or length")
        count = 0
        with target.open("wb") as stream:
            started = time.monotonic()
            while block := response.read(MIB):
                count += len(block)
                if meter is not None:
                    meter["download_bytes"] += len(block)
                if count > row["size_bytes"] or time.monotonic() >= deadline:
                    raise ValueError("Input exceeded its frozen byte or startup budget")
                checksum.update(block)
                stream.write(block)
                if bytes_per_second and count < row['size_bytes']:
                    # Pace this initializer on hosts where the input store shares a disk with K3s.
                    next_block = started + count / bytes_per_second
                    if next_block >= deadline:
                        raise ValueError("Input cannot finish within its startup budget")
                    delay = next_block - time.monotonic()
                    if delay > 0:
                        time.sleep(delay)
    if count != row["size_bytes"] or checksum.hexdigest() != row["sha256"]:
        raise ValueError("Downloaded input differs from its frozen digest")


def stage(envelope, control, root):
    payload = envelope["payload"]
    if payload["schema"] != OBJECT_SCHEMA or payload["input_subdirectory"] != "bundle":
        raise ValueError("Initializer requires an immutable input revision")
    deadline = time.monotonic() + control.bootstrap_wait
    root = ordinary(root, ".")
    limit = envelope["requirements"]["ephemeral_storage_mib"] * MIB
    started = time.time()
    prepared = payload.get("prepared_generation")
    evaluation_seals = os.environ.get("SIM_PLATFORM_EVALUATION_INPUT_SEALS")
    bundle_meter = {"download_bytes": 0} if prepared or evaluation_seals else None
    volume = os.statvfs(root)
    limit = min(limit, volume.f_bavail * volume.f_frsize)
    used = _stage_area(control, root, "bundle", payload["artifact_ref"], payload["artifact_manifest_sha256"],
                       payload, limit, deadline, meter=bundle_meter)
    if prepared:
        from .generation_cache import pin, prepare
        from ..generation_release import CACHE_MOUNT
        cache = Path(CACHE_MOUNT)
        if envelope["handler"] == "generation.freeze":
            def fill(path):
                space = os.statvfs(path)
                capacity = space.f_bavail * space.f_frsize
                required = sum((payload.get(area + "_inputs") or {}).get("size_bytes", 0)
                               for area in ("source", "model")) + (payload.get("source_inputs") or {}).get("expanded_bytes", 0)
                if required >= capacity:
                    raise ValueError("Insufficient space on the generation input volume")
                return _fixed_inputs(control, path, payload, capacity, deadline, measure=True)
            seal, metrics = prepare(cache, prepared, payload, fill)
        else:
            if not os.statvfs(cache).f_flag & os.ST_RDONLY:
                raise ValueError("Generation input cache must be mounted read-only")
            with pin(cache, prepared, verify=False) as seal:
                metrics = {"fixed_download_bytes": 0, "download_seconds": 0, "unpack_seconds": 0}
        receipt = {**metrics, "started_at_unix": started, "finished_at_unix": time.time(),
                   "bundle_download_bytes": bundle_meter["download_bytes"], "seal_sha256": digest(seal),
                   "key": prepared["key"], "files": seal["files"]}
        (root / "generation-input-stage.json").write_text(json.dumps(receipt))
        print(json.dumps({"event": "generation_input_stage", **receipt}), flush=True)
        return
    if evaluation_seals:
        from .evaluation_inputs import MODEL_RECEIPT, verify_replicas
        from local_platform.native.input_stamp import SOURCE_RECEIPT
        seals = json.loads(evaluation_seals)
        verify_replicas(root, payload, seals, deadline)
        for area, name in (("source", SOURCE_RECEIPT), ("model", MODEL_RECEIPT)):
            if area in seals:
                with (root / name).open("w") as receipt:
                    json.dump({"binding": payload[area + "_inputs"], "seal": seals[area],
                               "directory": str(root / area)}, receipt)
        print(json.dumps({"event": "evaluation_input_stage", "fixed_download_bytes": 0, "unpack_seconds": 0,
                          "bundle_download_bytes": bundle_meter["download_bytes"], "started_at_unix": started,
                          "finished_at_unix": time.time()}), flush=True)
        return
    _fixed_inputs(control, root, payload, limit - used, deadline)


def _fixed_inputs(control, root, payload, limit, deadline, *, measure=False):
    started = time.monotonic()
    meter = {"download_bytes": 0} if measure else None
    used = 0
    unpack_seconds = 0
    model = payload.get("model_inputs")
    if model:
        used += _stage_area(control, root, "model", model["ref"], model["sha256"], payload, limit, deadline, meter=meter)
    source = payload.get("source_inputs")
    if source:
        from .native_package import unpack
        from .source_layout import ARCHIVE, registration
        if used + source["size_bytes"] + source["expanded_bytes"] >= limit:
            raise ValueError("Native source expansion exceeds the remaining Pod storage")
        _stage_area(control, root, "source-package", source["ref"], source["sha256"], payload, limit - used, deadline,
                    meter=meter)

        def check_time():
            if time.monotonic() >= deadline:
                raise TimeoutError("Startup deadline expired during native source expansion")

        archive = root / "source-package" / ARCHIVE
        unpack_start = time.monotonic()
        unpack(archive, root / "source", source, check_time, registration(source["layout"]))
        unpack_seconds = time.monotonic() - unpack_start
        if measure:
            archive.unlink()
            archive.parent.rmdir()
    return {"fixed_download_bytes": meter["download_bytes"] if meter else 0,
            "download_seconds": round(time.monotonic() - started - unpack_seconds, 6),
            "unpack_seconds": round(unpack_seconds, 6)}


def _stage_area(control, root, area, ref, checksum, payload, limit, deadline, *, meter=None):
    from .materialize import verify_tree

    destination = ordinary(root, area, exists=False)
    mounted_model = area == "model" and os.environ.get("SIM_PLATFORM_VERIFY_MOUNTED_MODEL") == "1"
    if mounted_model and (not destination.is_dir() or not os.statvfs(destination).f_flag & os.ST_RDONLY):
        raise ValueError("Published model requires a read-only input mount")
    with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as tmp:
        directory = Path(tmp) / "bundle"
        directory.mkdir()
        if area == "bundle":
            (directory / "files").mkdir()
        offset = total = 0
        entries = {}
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError("Input staging deadline expired")
            page = control.call("stage-inputs", offset=offset, area=area)
            if (
                page["ref"] != ref
                or page["manifest_sha256"] != checksum
                or not 1 <= page["file_count"] <= MAX_FILES
                or not page["files"]
            ):
                raise ValueError("Stage grant differs from the frozen input revision")
            retry = False
            for row in page["files"]:
                path = relative(row["path"])
                if path in entries or row["size_bytes"] < 0 or total + row["size_bytes"] >= limit:
                    raise ValueError("Input file inventory exceeds the Pod allocation")
                if not mounted_model:
                    target = ordinary(directory, path, exists=False)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        if meter is None:
                            receive_file(row, target, deadline)
                        else:
                            receive_file(row, target, deadline, meter)
                    except (TransferUnavailable, ConnectionError, TimeoutError):
                        # Renew the grant for the same offset and object version.
                        time.sleep(min(0.2, max(0, deadline - time.monotonic())))
                        retry = True
                        break
                total += row["size_bytes"]
                entries[path] = row
                offset += 1
            if retry:
                continue
            if page["next_offset"] is None:
                if offset != page["file_count"]:
                    raise ValueError("Input stage grant omitted declared files")
                break
            if page["next_offset"] != offset:
                raise ValueError("Input grant pagination changed")
        if area == "bundle":
            content, _ = bundle_inputs(payload, directory)
            if content["sha256"] != payload["input_manifest_sha256"]:
                raise ValueError("Portable manifest differs from the frozen input inventory")
        else:
            inventory = [{k: row[k] for k in ("path", "size_bytes", "sha256")} for row in entries.values()]
            binding = payload["model_inputs" if area == "model" else "source_inputs"]
            if digest(inventory) != binding["content_sha256"] or total != binding["size_bytes"]:
                raise ValueError("Staged input differs from the frozen administrator inventory")
        if destination.exists():
            verify_tree(destination, entries.values())
        else:
            directory.rename(destination)
        if mounted_model:
            if time.monotonic() >= deadline:
                raise TimeoutError("Startup deadline expired checking the published model")
            print(json.dumps({"event": "published_model_verified", "manifest_sha256": checksum,
                              "files": len(entries), "verified_bytes": total, "download_bytes": 0}), flush=True)
        return total


def upload_outputs(control, context, output, manifest, descriptor):
    files = [*manifest["files"], {k: descriptor[k] for k in ("path", "size_bytes", "sha256")}]
    receipt = control.call("open-upload", files=files)

    def transfer(action, **fields):
        return control.call("transfer", upload_id=receipt["upload_id"], action=action, **fields)

    if receipt["state"] == "OPEN":
        for row in files:
            path = row["path"]
            file = ordinary(output, path)
            if file_identity(file) != {k: row[k] for k in ("size_bytes", "sha256")}:
                raise ValueError("Output changed before upload")
            while True:
                context.check()
                try:
                    ticket = transfer("ticket", path=path)
                    if ticket.get("version_id"):
                        break
                    with file.open("rb") as stream:
                        if ticket.get("multipart"):
                            progress = transfer("progress", path=path)
                            if progress["state"] != "COMPLETING":
                                done = {p["part"]: p["size_bytes"] for p in progress["parts"]}
                                for part in range(1, ticket["parts"] + 1):
                                    context.check()
                                    data = stream.read(ticket["part_size"])
                                    if done.get(part) == len(data):
                                        continue
                                    part_ticket = transfer("ticket", path=path, part=part)
                                    put(part_ticket, data)
                            transfer("complete-file", path=path)
                        else:
                            version = put(ticket, stream.read(ticket["size_bytes"] + 1))
                            transfer("confirm", path=path, version_id=version)
                    break
                except TransferUnavailable:
                    context.check()
                    time.sleep(0.2)
    context.check()
    sealed = transfer("seal")
    return {"artifact_ref": sealed["ref"], "artifact_manifest_sha256": sealed["artifact_manifest_sha256"]}


def put(ticket, data):
    if len(data) != ticket["size_bytes"]:
        raise ValueError("Output part differs from its declared length")
    request = Request(ticket["url"], data=data, method="PUT", headers={"Content-Length": str(len(data))})
    with closing(transfer_request(request)) as response:
        return response.headers.get("x-amz-version-id")


def main():
    from ..worker import ControlClient

    raw = Path(os.environ["SIM_PLATFORM_JOB_ENVELOPE_PATH"]).read_bytes()
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("Initializer envelope exceeds its size budget")
    envelope = json.loads(raw)
    validate_envelope(envelope)
    control = ControlClient(envelope, os.environ["SIM_PLATFORM_WORKER_TOKEN"], os.environ["SIM_PLATFORM_POD_UID"])
    stage(envelope, control, Path(os.environ["SIM_PLATFORM_INPUT_ROOT"]))


if __name__ == "__main__":
    main()
