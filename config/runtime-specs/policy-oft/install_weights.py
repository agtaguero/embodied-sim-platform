"""Download a fixed public OFT checkpoint and manifest verified inference files."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

REPOSITORY = "moojink/openvla-7b-oft-finetuned-libero-10"
REVISION = "95220f9a3421a7ff12d4218e73d09ade830fa9a3"
SOURCE_REVISION = "e4287e94541f459edc4feabc4e181f537cd569a8"
FILES = [
    "added_tokens.json", "config.json", "dataset_statistics.json", "generation_config.json",
    "model.safetensors.index.json", "preprocessor_config.json", "processor_config.json",
    "special_tokens_map.json", "tokenizer.json", "tokenizer.model", "tokenizer_config.json",
    *[f"model-{i:05d}-of-00004.safetensors" for i in range(1, 5)],
]
ORIGINAL_COMPONENTS = ["action_head--150000_checkpoint.pt", "proprio_projector--150000_checkpoint.pt"]


def digest(path, algorithm="sha256"):
    h = hashlib.new(algorithm)
    if algorithm == "sha1":
        h.update(f"blob {path.stat().st_size}\0".encode())
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("checkpoint_dir", type=Path)
    parser.add_argument("--manifest", action="store_true", help="Verify files and write installation.json, after conversion")
    parser.add_argument("--download-mode", choices=("huggingface", "aria2"), default="huggingface")
    parser.add_argument("--temporary-dir", type=Path)
    parser.add_argument("--connections-per-file", type=int, choices=range(1, 17), default=8)
    parser.add_argument("--parallel-files", type=int, choices=range(1, 4), default=2)
    args = parser.parse_args()
    directory = args.checkpoint_dir.resolve()
    metadata = json.loads(Path(__file__).with_name("upstream-model-metadata.json").read_text())
    if metadata["sha"] != REVISION or metadata["id"] != REPOSITORY:
        raise ValueError("Upstream metadata identity mismatch")
    remote = {entry["rfilename"]: entry for entry in metadata["siblings"]}
    def verify_file(path, expected):
        if (not path.is_file() or path.with_name(path.name + ".aria2").exists()
                or path.stat().st_size != expected["size"]):
            return False
        return (digest(path) == expected["lfs"]["sha256"] if expected.get("lfs")
                else digest(path, "sha1") == expected["blobId"])
    if not args.manifest:
        if args.download_mode == "aria2":
            executable = shutil.which("aria2c")
            if not executable or args.temporary_dir is None:
                raise ValueError("aria2 mode needs aria2c and --temporary-dir")
            directory.mkdir(parents=True, exist_ok=True)
            temporary = args.temporary_dir.resolve()
            temporary.mkdir(parents=True, exist_ok=True)
            pending, lines = [], []
            # Publish the small heads early so restricted conversion can be
            # checked while the much larger merged model continues downloading.
            for name in ORIGINAL_COMPONENTS + FILES:
                expected = remote[name]
                if verify_file(directory / name, expected):
                    continue
                if verify_file(temporary / name, expected):
                    (temporary / name).replace(directory / name)
                    continue
                pending.append(name)
                lines.extend([f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/{name}",
                              f" dir={temporary}", f" out={name}"])
                if expected.get("lfs"):
                    lines.append(f" checksum=sha-256={expected['lfs']['sha256']}")
            if lines:
                request_file = temporary / "download-list.txt"
                request_file.write_text("\n".join(lines) + "\n")
                log = temporary / "download.log"
                # Native aria2 validates HTTP Content-Range while resuming each
                # segment. Full pinned LFS/Git digests are still checked below.
                with log.open("a") as stream:
                    completed = subprocess.run([
                        executable, "--input-file=" + str(request_file), "--continue=true",
                        f"--max-concurrent-downloads={args.parallel_files}",
                        f"--max-connection-per-server={args.connections_per_file}",
                        f"--split={args.connections_per_file}",
                        "--min-split-size=4M", "--file-allocation=none", "--max-tries=3", "--retry-wait=3",
                        # Per-connection speed varies on the official CDN. A
                        # minimum speed aborts healthy multi-part transfers.
                        "--timeout=60", "--connect-timeout=20", "--check-certificate=true",
                        "--auto-file-renaming=false", "--console-log-level=error", "--summary-interval=0",
                        "--download-result=hide", "--show-console-readout=false", "--enable-color=false",
                    ], stdout=stream, stderr=subprocess.STDOUT)
                failures = []
                for name in pending:
                    if verify_file(temporary / name, remote[name]):
                        (temporary / name).replace(directory / name)
                        print(f"Verified official file: {name}", flush=True)
                    else:
                        failures.append(name)
                if completed.returncode or failures:
                    raise RuntimeError(f"Official download incomplete (exit {completed.returncode}); retry resumes partial segments: {failures}")
            return
        from huggingface_hub import snapshot_download
        snapshot_download(REPOSITORY, revision=REVISION, local_dir=str(directory),
                          allow_patterns=FILES + ORIGINAL_COMPONENTS, max_workers=2)
        return
    result = {"algorithm": "oft-libero10", "repository": REPOSITORY, "revision": REVISION,
              "source_revision": SOURCE_REVISION,
              "transformers_source_revision": "bc339d9ad707454c0c115970db43c260067c61ab", "files": []}
    for name in FILES:
        path, expected = directory / name, remote[name]
        sha = digest(path)
        if path.stat().st_size != expected["size"]:
            raise ValueError(f"Size differs from upstream: {name}")
        if expected.get("lfs"):
            if sha != expected["lfs"]["sha256"]:
                raise ValueError(f"LFS digest differs from upstream: {name}")
        elif digest(path, "sha1") != expected["blobId"]:
            raise ValueError(f"Git blob differs from upstream: {name}")
        result["files"].append({"path": name, "sha256": sha, "size_bytes": path.stat().st_size})
    converted = json.loads((directory / "safe_components.json").read_text())
    if converted["model_revision"] != REVISION:
        raise ValueError("Converted components came from another revision")
    result["converted_from"] = converted
    for name in ("action_head", "proprio_projector"):
        entry = converted["components"][name]
        path = directory / f"{name}.safetensors"
        sha = digest(path)
        if sha != entry["safetensors_sha256"]:
            raise ValueError(f"Converted head digest mismatch: {name}")
        result["files"].append({"path": path.name, "sha256": sha, "size_bytes": path.stat().st_size})
    path = directory / "safe_components.json"
    result["files"].append({"path": path.name, "sha256": digest(path), "size_bytes": path.stat().st_size})
    temporary_manifest = directory / ".installation.partial"
    temporary_manifest.write_text(json.dumps(result, indent=2) + "\n")
    temporary_manifest.replace(directory / "installation.json")
    print(f"Verified {len(result['files'])} inference files; no readiness assertion was written")


if __name__ == "__main__":
    main()
