"""Pin verified prefixes of one offline batch. A checkpoint alone conveys no build or release authority."""

from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path
import sys
import tempfile

if __package__:
    from . import build_staged_image as single
else:
    import build_staged_image as single


def _request(options, jobs, event_id):
    # Preserve the role order and the originally supplied --existing pins. Only the
    # destination can change between attempts. The event does not cover budgets.
    def pin(pair):
        return (str(pair[0]), pair[1]) if pair else None

    return single.release.fingerprint(dict(
        initial=options.initial, source_commit=options.commit, event_id=event_id,
        handoff=pin(options.handoff), state=str(options.state) if options.state else None,
        bases={key: getattr(options, key.lower(), None) for key in single.offline.DEFAULTS},
        inputs=pin(options.inputs), extensions=[pin(pair) for pair in options.extend_catalog], limits=pin(options.limits),
        scratch_directory=str(options.scratch_directory), scratch_free_bytes=options.scratch_free_bytes,
        roles=[(role, pin(job.staged), job.peak_bytes, pin(job.existing)) for role, job in jobs.items()],
    ))


def _name(count):
    return f".batch-progress-{count:04d}"


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _missing(root, role, job, path):
    request = json.loads(single._read(path), object_pairs_hook=single._unique)
    stage = single.pinned(*job.staged)
    return request == dict(schema=single.HELD, blockers=["missing-build-receipt"], role=role,
                           source_commit=stage["source_commit"], expected_tag=single.expected_tag(root, stage),
                           staged_sha256=job.staged[1], limits_sha256=job.limits[1])


def _receipt(path, role, pin, ident):
    if (path.name != role + ".json" or single.inventory.pending_receipt(path)
            or not single.inventory.ID.fullmatch(ident)):
        raise ValueError("Expected the original published local receipt for " + role)
    value = single.pinned(path, pin)
    if (value.get("schema") != "sim-platform-local-image.v1" or value.get("role") != role
            or value.get("local_id") != ident or "build_check" in value):
        raise ValueError("Expected an ordinary verified local receipt for " + role)
    return dict(role=role, path=str(path), sha256=pin, local_id=ident)


class Progress:
    def __init__(self, root, options, jobs, event_id):
        self.directory = options.build_directory
        if not self.directory:
            raise ValueError("Recording or resuming requires a new empty --build-directory")
        self.request = _request(options, jobs, event_id)
        self.order = [role for role, job in jobs.items() if not job.existing]
        self.receipts = []
        self.continuations = None
        if getattr(options, "resume", None):
            try:
                self._restore(root, jobs, *options.resume)
                prefix = single.release.fingerprint(self._record())
                self.continuations = options.scratch_directory / (".batch-resume-" + prefix)
            except (AttributeError, KeyError, TypeError) as exc:
                raise ValueError("Missing or malformed batch checkpoint fields") from exc

    def _record(self):
        return dict(schema="sim-platform-batch-progress.v1", request_sha256=self.request, receipts=self.receipts)

    def _restore(self, root, jobs, source, pin):
        checkpoint = Path(source)
        data = single.pinned(checkpoint, pin)
        rows = data["receipts"]
        if (not isinstance(rows, list) or not 0 < len(rows) <= len(self.order)
                or checkpoint.name != _name(len(rows)) or single.inventory.pending_receipt(checkpoint)
                or data["request_sha256"] != self.request):
            raise ValueError("Batch checkpoint does not match the complete request")
        expected = set()
        for index, item in enumerate(rows):
            role = self.order[index]
            path = Path(item["path"])
            row = _receipt(path, role, item["sha256"], item["local_id"])
            if path.parent == checkpoint.parent:
                expected.update([path.name, _name(index + 1)])
            elif expected:
                raise ValueError("Discontinuous batch checkpoint")
            self.receipts.append(row)
            # The regular preflight and final readback still verify recipe, bases, tag and inventory.
            jobs[role].existing = (str(path), row["sha256"])
            jobs[role].build = None
        if not expected or self._record() != data:
            raise ValueError("Incomplete or inconsistent batch checkpoint")
        actual = {item.name for item in checkpoint.parent.iterdir()}
        if actual == expected:
            return
        # A failed command may leave a held intent before producing any receipt. Never
        # consume it. If the tag exists the regular preflight will block the new build.
        if len(rows) < len(self.order):
            role = self.order[len(rows)]
            failed = checkpoint.parent / (role + ".json")
            if actual == expected | {failed.name} and _missing(root, role, jobs[role], failed):
                return
        raise ValueError("Stale checkpoint or unaccounted batch output. Review the original directory")

    def before_build(self, root, jobs):
        """Under the scratch lock, account for every attempted continuation of this exact prefix."""
        index = self.continuations
        if index is None:
            return
        role = self.order[len(self.receipts)]
        if index.resolve() != index or index == self.directory:
            raise ValueError("Invalid batch resume directory")
        index.mkdir(mode=0o700, exist_ok=True)
        _sync(index.parent)
        # A resumed batch can stop before emitting its own checkpoint. Its hold must
        # still be visible if a later attempt selects the original prefix again.
        for entry in index.iterdir():
            raw = single._read(entry)
            directory = Path(os.fsdecode(raw))
            intent = directory / (role + ".json")
            if (sha256(raw).hexdigest() != entry.name or directory.resolve() != directory
                    or not directory.is_dir() or list(islice(directory.iterdir(), 2)) != [intent]
                    or not _missing(root, role, jobs[role], intent)):
                raise ValueError("Stale checkpoint or unaccounted continuation. Review the previous resume directory")
        raw = os.fsencode(self.directory)
        single._write_new(index / sha256(raw).hexdigest(), raw)
        _sync(index)
        # Further roles in this attempt share the same output directory. Each new
        # checkpoint checks that directory and has its own distinct prefix.
        self.continuations = None

    def record(self, path, result):
        role = self.order[len(self.receipts)]
        if (result["role"] != role or result["decision"] != "built" or result["verified"] is not True
                or result["built"] is not True or result["blockers"] or path.parent != self.directory):
            raise ValueError("Cannot checkpoint an unverified build")
        self.receipts.append(_receipt(path, role, result["receipt_sha256"], result["local_id"]))
        target = self.directory / _name(len(self.receipts))
        raw = (json.dumps(self._record(), sort_keys=True, allow_nan=False) + "\n").encode()
        # Only fully written, never overwritten files become visible under the checkpoint name.
        with tempfile.NamedTemporaryFile(dir=self.directory, prefix=single.inventory.PENDING) as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
            os.link(out.name, target)
        _sync(self.directory)
        print(json.dumps(dict(batch_progress=str(target), sha256=sha256(raw).hexdigest())), file=sys.stderr, flush=True)
