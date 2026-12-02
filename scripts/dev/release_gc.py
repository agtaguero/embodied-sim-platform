"""Run Distribution GC behind a drained writer; keep the independent pull endpoints online."""

import json
from pathlib import Path
import subprocess
import time
from urllib.parse import urlsplit


def compact(site, directory, clients):
    if (directory / "pending.json").exists():
        print("Pending release protects all prepared content")
        return
    if not (directory / "releases.json").exists():
        raise ValueError("Enroll a release before compacting its stores")
    config_dir = Path(site["registryConfigDirectory"])
    for name, registry in clients.items():
        if name not in {"candidate", "formal"}:
            raise ValueError("Unknown registry store")
        stamp = directory / ("last-gc-" + name)
        if stamp.exists() and time.time() - stamp.stat().st_mtime < 7 * 86400:
            continue
        config = json.loads((config_dir / ("registry-" + name + "-writer.json")).read_bytes())
        endpoint = urlsplit(registry.url)
        if config["http"]["addr"] != endpoint.netloc:
            raise ValueError("Writer service and registry client differ")
        repos = Path(config["storage"]["filesystem"]["rootdirectory"]) / "docker/registry/v2/repositories"
        uploads = repos.rglob("_uploads/*")
        if any(any(f.stat().st_mtime > time.time() - 3600 for f in session.rglob("*") if f.is_file()) for session in uploads):
            print("Recent upload, deferred", name)
            continue
        def inventory():
            return {(repo, tag): registry.manifest(repo, tag)[0] for repo in registry.repositories() for tag in registry.tags(repo)}
        before = inventory()
        connected = subprocess.check_output(["ss", "-Hnt", "state", "established", "sport", "=", ":" + str(endpoint.port)])
        if connected.strip():
            print("Writer has active connections, deferred", name)
            continue
        subprocess.run(["systemctl", "--user", "is-active", "--quiet", "sim-platform-registry-" + name + "-writer.service"], check=True)
        # The GC unit's ExecStopPost restores the writer even if the collector fails or is killed.
        subprocess.run(["systemctl", "--user", "start", "sim-platform-image-gc@" + name + ".service"], check=True)
        for attempt in range(20):
            try:
                registry.request("GET", "/v2/")
                break
            except OSError:
                if attempt == 19:
                    raise
                time.sleep(.25)
        if inventory() != before:
            raise ValueError(f"Registry catalog changed during garbage collection: {name}")
        stamp.touch(mode=0o600)
        print("Verified after garbage collection", name, len(before))
