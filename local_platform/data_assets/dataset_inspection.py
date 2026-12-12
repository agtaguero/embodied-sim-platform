"""Bounded dataset validation owned by a fixed local/remote worker entry point."""
import json
import hashlib
from pathlib import Path
import sys
import zipfile

from .dataset import atomic_json, file_digest, read_episode, read_json, safe_path, source_fingerprint
from .manifest import read_manifest


def code_identity():
    from local_platform.native.source_identity import with_execution_dependencies
    root = Path(__file__).resolve().parents[2]
    names = with_execution_dependencies(root, ['local_platform/data_assets/dataset_inspection.py'])
    sources = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in names}
    return hashlib.sha256(json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def inspect_dataset(directory, dataset_id, manifest_sha256):
    directory = Path(directory)
    safe_path(directory, "manifest.json")
    manifest = read_manifest(directory)
    if manifest.get("id") != dataset_id or manifest["sha256"] != manifest_sha256:
        raise ValueError("Published manifest identity changed")
    if manifest["status"] not in {"READY", "PARTIAL"} or not manifest["episodes"]:
        raise ValueError("Dataset has no published usable episodes")
    split = manifest.get("split")
    if split not in {"TRAIN", "DEV", "TEST"}:
        raise ValueError("Dataset split is invalid")
    files, metadata_items, families, fingerprints, names, candidate_ids = [], [], {}, {}, set(), set()
    def file_info(name, format_name):
        if name in names:
            raise ValueError("Dataset repeats a managed file")
        path = safe_path(directory, name)
        names.add(name)
        files.append({"path": name, "sha256": file_digest(path), "size_bytes": path.stat().st_size,
                      "format": format_name})
    file_info("manifest.json", "local-generation-dataset.v1")
    for entry in manifest["episodes"]:
        if not safe_path(directory, entry["path"]).is_file():
            raise FileNotFoundError("Missing episode metadata")
        try:
            metadata, arrays = read_episode(directory, entry["path"])
        except AttributeError as exc:
            if exc.name != "get" or type(exc.obj) not in (list, str, int, float, bool, type(None)):
                raise
            raise ValueError("Episode metadata must be a JSON object") from exc
        family = entry.get("source_family_id")
        if (not isinstance(family, str) or not family or metadata.get("source_family_id") != family
                or metadata["sha256"] != entry["sha256"] or metadata["candidate_id"] != entry["candidate_id"]
                or metadata["T"] != entry["T"] or entry.get("split") != split or metadata["split"] != split
                or metadata["candidate_id"] in candidate_ids or metadata["task_id"] != manifest.get("task_id")):
            raise ValueError("Dataset episode identity or source lineage differs")
        candidate_ids.add(metadata["candidate_id"])
        families[family] = split
        fingerprint = source_fingerprint(metadata, arrays)
        fingerprints["source-" + fingerprint] = split
        if manifest.get("composition"):
            group = manifest["composition"]["episodes"][len(metadata_items)]
            if (fingerprint != group["fingerprint"]
                    or metadata.get("provenance", {}).get("composition", {}).get("sources") != group["sources"]):
                raise ValueError("Composition bytes differ from their frozen source mapping")
        file_info(entry["path"], "local-generation-episode.v1")
        file_info(metadata["array_file"], "npz")
        if (files[-1]["sha256"] != metadata["array_sha256"] or files[-1]["size_bytes"] != metadata["size_bytes"]
                or read_json(safe_path(directory, entry["path"])) != metadata):
            raise ValueError("Episode changed during validation")
        metadata_items.append(metadata)
    if read_manifest(directory) != manifest:
        raise ValueError("Dataset changed during validation")
    # Byte aliases keep declarations of the exact same managed files from
    # acquiring a conflicting split, without trusting a declaration as a check.
    families.update({"file-sha256-" + entry["sha256"]: split for entry in files})
    return manifest, files, metadata_items, dict(families, **fingerprints)



def run(request, *, report_invalid=False):
    if set(request) != {'directory', 'dataset_id', 'manifest_sha256', 'implementation_sha256'}:
        raise ValueError('Dataset inspection requires its fixed content request')
    before = code_identity()
    if request['implementation_sha256'] != before:
        raise ValueError('Dataset inspection code differs from its frozen request')
    try:
        manifest, files, metadata, families = inspect_dataset(request['directory'], request['dataset_id'], request['manifest_sha256'])
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError, ValueError, KeyError, TypeError,
            IndexError, EOFError, zipfile.BadZipFile) as exc:
        if not report_invalid:
            raise
        # A completed inspection can reject its input. Startup, I/O service and
        # identity failures must still fail the worker without issuing a verdict.
        result = {'failure': 'MISSING' if isinstance(exc, FileNotFoundError) else 'CORRUPT',
                  'dataset_id': request['dataset_id'], 'manifest_sha256': request['manifest_sha256']}
    else:
        result = {'manifest': manifest, 'files': files, 'metadata': metadata, 'families': families}
    if code_identity() != before:
        raise ValueError('Dataset inspection code changed during execution')
    return dict(result, implementation_sha256=before)


def main():
    if len(sys.argv) != 3:
        raise ValueError('Expected fixed request and response paths')
    request, response = map(Path, sys.argv[1:])
    if request.stat().st_size > 65536:
        raise ValueError('Dataset inspection request exceeds its byte budget')
    try:
        value = {'ok': True, 'result': run(json.loads(request.read_bytes()), report_invalid=True)}
    except (OSError, ValueError, KeyError, TypeError, EOFError, zipfile.BadZipFile) as exc:
        value = {'ok': False, 'error': str(exc)[:1000]}
    atomic_json(response, value)
    return 0 if value['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
