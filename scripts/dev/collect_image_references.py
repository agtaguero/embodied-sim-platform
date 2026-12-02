"""Collect image pins from active Kubernetes workloads and their mounted configuration."""

import argparse
import json
import re
import subprocess
from pathlib import Path

if __package__:
    from .release_registry import DIGEST, REPO, Registry
else:
    from release_registry import DIGEST, REPO, Registry


def workload_template(item):
    kind, spec, status = item["kind"], item.get("spec", {}), item.get("status", {})
    if kind == "Pod":
        return spec if status.get("phase") not in {"Succeeded", "Failed"} else None
    if kind == "Job" and any(c.get("status") == "True" and c["type"] in {"Complete", "Failed"}
                             for c in status.get("conditions", [])):
        return None
    if kind == "ReplicaSet" and not (spec.get("replicas") or status.get("replicas")):
        return None
    if kind == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    return spec["template"]["spec"]


def workload_inputs(items):
    images, maps = set(), set()
    for item in items:
        pod = workload_template(item)
        if pod is None:
            continue
        ns = item["metadata"]["namespace"]
        for group in ("containers", "initContainers", "ephemeralContainers"):
            for container in pod.get(group, []):
                images.add(container["image"])
                for env in container.get("envFrom", []):
                    if "configMapRef" in env:
                        maps.add((ns, env["configMapRef"]["name"]))
                for env in container.get("env", []):
                    source = env.get("valueFrom", {}).get("configMapKeyRef")
                    if source:
                        maps.add((ns, source["name"]))
        for vol in pod.get("volumes", []):
            for source in [vol, *vol.get("projected", {}).get("sources", [])]:
                if "configMap" in source:
                    maps.add((ns, source["configMap"]["name"]))
    return images, maps


def collect(kubectl, authorities, registry):
    def get(resources):
        command = [*kubectl, "get", resources, "-A", "--request-timeout=30s", "-o", "json"]
        return json.loads(subprocess.check_output(command))["items"]

    items = get("pods,deployments,statefulsets,daemonsets,replicasets,jobs,cronjobs,replicationcontrollers")
    images, mounted = workload_inputs(items)
    hosts = "|".join(re.escape(host) for host in authorities)
    pattern = re.compile(rf"(?:{hosts})/[a-z0-9._/-]+(?:(?::[\w.-]+)?@sha256:[a-f0-9]{{64}}|:[\w.-]+)")
    for cm in get("configmaps"):
        key = (cm["metadata"]["namespace"], cm["metadata"]["name"])
        if key in mounted:
            for contents in cm.get("data", {}).values():
                images.update(pattern.findall(contents))
    refs = set()
    for image in images:
        host, _, name = image.partition("/")
        if host not in authorities:
            continue
        if "@" in name:
            name, digest = name.split("@")
            name = name.split(":")[0]
        else:
            name, _, tag = name.partition(":")
            digest = registry.manifest(name, tag or "latest")[0]
        if not REPO.fullmatch(name) or not DIGEST.fullmatch(digest):
            raise ValueError(f"Invalid private workload image: {image}")
        refs.add(name + "@" + digest)
    return refs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--authority", action="append", required=True, help="Registry address used in image names")
    parser.add_argument("--kubeconfig", action="append", type=Path, default=[])
    parser.add_argument("--kubectl", default="kubectl")
    parser.add_argument("--k3d-node", action="append", default=[], help="Query the kubelet's cluster through a Docker node")
    parser.add_argument("--also", action="append", type=Path, default=[], help="Additional exact references for recovery or in-flight work")
    args = parser.parse_args()
    clients = [[args.kubectl, "--kubeconfig", str(path)] for path in args.kubeconfig]
    clients.extend(["docker", "exec", node, "kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml"]
                   for node in args.k3d_node)
    if not clients:
        parser.error("Choose at least one cluster")
    refs = set()
    for path in args.also:
        refs.update(json.loads(path.read_bytes()))
    for client in clients:
        refs.update(collect(client, args.authority, Registry(args.registry)))
    print(json.dumps(sorted(refs), indent=2))


if __name__ == "__main__":
    main()
