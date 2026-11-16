"""`config/version.json` is the only place the release version is written."""
import json
from pathlib import Path
import subprocess

from local_platform.version import VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_service_and_interface_read_the_single_version_source():
    assert VERSION == json.loads((ROOT / "config/version.json").read_text())["version"]
    tracked = subprocess.run(["git", "ls-files", "-z", "local_platform", "apps/web", "scripts", "config"],
                             cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    copies = [name for name in tracked if name and name != "config/version.json"
              and (ROOT / name).is_file() and VERSION in (ROOT / name).read_text(errors="ignore")]
    assert copies == []
    assert "release.version" in (ROOT / "apps/web/vite.config.ts").read_text()
