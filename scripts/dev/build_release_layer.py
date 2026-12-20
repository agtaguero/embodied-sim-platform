"""Build a reviewed application or Web layer on a digest-pinned qualified runtime."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .build_capability_image import ROOT, git, pinned, result_identity
else:
    from build_capability_image import ROOT, git, pinned, result_identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role")
    parser.add_argument("--base", required=True, help="Qualified runtime repository@sha256:digest")
    parser.add_argument("--context", type=Path, required=True, help="Prepared build directory containing layer/")
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--target", choices=("application", "web", "robotwin-installation"))
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    roles = json.loads((ROOT / "config/kubernetes/images/catalog.json").read_bytes())
    if args.role not in roles or "dockerfile" not in roles[args.role]:
        parser.error("Choose a project-built role from the catalog")
    if not (args.context / "layer").is_dir() or {f.name for f in args.context.iterdir()} != {"layer"}:
        parser.error("Use a dedicated context containing only the reviewed layer/ directory")
    base = pinned(args.base)
    rev = git(ROOT, "rev-parse", "--verify", "--end-of-options", args.commit + "^{commit}")
    date = git(ROOT, "show", "-s", "--format=%cs", rev).replace("-", "")
    recipe = "config/kubernetes/images/Dockerfile.release"
    definition = subprocess.check_output(["git", "-C", str(ROOT), "show", rev + ":" + recipe])
    default_target = "web" if args.role == "web" else "application"
    target = args.target or default_target
    if target != default_target and (args.role, target) != ("bench-robotwin", "robotwin-installation"):
        parser.error("The selected release target does not apply to this image role")
    if target == "robotwin-installation":
        entries = list((args.context / "layer").iterdir())
        if ({f.name for f in entries} != {"runtime-assets.json", "background_texture.zip.revision"}
                or any(f.is_symlink() or not f.is_file() for f in entries)):
            parser.error("Use the official RoboTwin background revision and installation receipt")
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    if args.receipt.exists():
        parser.error("Choose a new receipt path")
    with tempfile.TemporaryDirectory() as tmp:
        dockerfile = Path(tmp) / "Dockerfile"
        dockerfile.write_bytes(definition)
        meta = Path(tmp) / "build.json"
        subprocess.run(["docker", "buildx", "build", "--load", "--provenance=false", "--network=none",
                        "--file", str(dockerfile), "--target", target, "--build-arg", "RUNTIME_IMAGE=" + base,
                        "--label", "org.opencontainers.image.revision=" + rev,
                        "--metadata-file", str(meta), str(args.context)], check=True)
        result = json.loads(meta.read_bytes())
        digest = result["containerimage.digest"]
        pinned("result@" + digest)
        local_id = result.get("containerimage.config.digest", digest)
        # Containerd and classic Docker stores expose different image IDs.
        fields = '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}'
        identity = subprocess.run(["docker", "image", "inspect", "--format", fields, digest],
                                  capture_output=True, text=True)
        if identity.returncode != 0 and digest != local_id:
            identity = subprocess.run(["docker", "image", "inspect", "--format", fields, local_id],
                                      check=True, capture_output=True, text=True)
        identity.check_returncode()
        image_id, _, observed_revision = identity.stdout.strip().partition(" ")
        identifiers = result_identity(result, image_id)
        if observed_revision != rev:
            raise ValueError("Built image revision differs from the selected Git commit")
        tag = f"sim-platform-build/{args.role}:build-{date}-g{rev[:12]}-{digest[7:19]}"
        subprocess.run(["docker", "image", "tag", image_id, tag], check=True)
        receipt = {**identifiers, "role": args.role, "source_commit": rev,
                   "dockerfile": recipe, "dockerfile_sha256": sha256(definition).hexdigest(), "target": target,
                   "base_images": {"RUNTIME_IMAGE": base}, "local_tag": tag}
        with args.receipt.open("x") as stream:
            json.dump(receipt, stream, indent=2, sort_keys=True)
            stream.write("\n")
        print(tag, identifiers.get("manifest_digest", "config-only=" + image_id))


if __name__ == "__main__":
    main()
