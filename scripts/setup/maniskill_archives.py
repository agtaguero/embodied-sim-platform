"""Use operator-supplied official ZIPs before asking ManiSkill for missing assets."""
import fcntl
import os
from dataclasses import replace
from pathlib import Path
import tempfile
from urllib.parse import unquote, urlsplit

from local_platform.runners import maniskill


def install_original(item, source, originals, asset_root, unpack):
    checksum, url = item.get("sha256"), item.get("url")
    if not checksum or not url:
        return
    filename = unquote(Path(urlsplit(url).path).name)
    archive = originals / filename
    if not filename.endswith(".zip") or not archive.is_file():
        return
    if source.url != url or source.checksum != checksum:
        raise ValueError(f"ManiSkill source differs from the registered archive for {item['id']}")
    target = asset_root / item["path"]
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = os.open(target.parent, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if maniskill._asset_present(target):
            return
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            stage = Path(directory)
            # The native downloader unlinks its input after extraction, even for file URLs.
            local = stage / "input" / filename
            local.parent.mkdir()
            local.symlink_to(archive.resolve())
            unpack(replace(source, url=local.as_uri(), output_dir=stage / "output",
                           target_path=target.name), verbose=False)
            extracted = stage / "output" / target.name
            if not maniskill._asset_present(extracted):
                raise ValueError(f"Archive did not yield the registered asset: {item['id']}")
            previous = stage / "previous"
            if target.exists():
                target.rename(previous)
            try:
                extracted.rename(target)
            except OSError:
                if previous.exists():
                    previous.rename(target)
                raise
            target.with_name(target.name + ".sim-platform-incomplete").unlink(missing_ok=True)
        print(f"Installed verified local ManiSkill archive: {filename}", flush=True)
    finally:
        os.close(lock)


def install(selection):
    originals = Path(os.environ.get("SIM_PLATFORM_MANISKILL_ARCHIVE_DIR", maniskill.DOWNLOAD_ROOT / "originals"))
    if originals.is_dir():
        import mani_skill.envs  # noqa: F401 - registers upstream assets
        from mani_skill.utils import assets, download_asset

        tasks = maniskill.catalog()["tasks"] if selection == "all" else [maniskill.task_metadata(selection)]
        required = {}
        for task in tasks:
            groups = [task["required_assets"]]
            if selection == "all":
                groups.extend(task["robot_assets"].values())
            for group in groups:
                required.update((item["id"], item) for item in group)
        asset_root = Path(os.environ.get("MS_ASSET_DIR", maniskill.ASSET_ROOT))
        for key, item in required.items():
            install_original(item, assets.DATA_SOURCES[key], originals, asset_root, download_asset.download)
    maniskill.install_assets(selection)


if __name__ == "__main__":
    import sys
    install(sys.argv[1])
