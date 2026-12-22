"""Prepare values or inspect an offline NVIDIA device-plugin render for a manually verified GPU pool."""

import argparse
from collections import Counter
import json
import re

import yaml

from local_platform.cluster_execution.models import dns_label
from scripts.dev import check_gpu_pair as pair, check_workstation_pilot as pilot

VERSION = "0.20.2"
LABEL = "nvidia.com/device-plugin.config"
MPS = "nvidia.com/mps.capable"
PAIRED = "paired-time-slicing"
MODES = ("exclusive", PAIRED)


def configuration(mode):
    if mode not in MODES:
        raise ValueError("Unknown GPU pool")
    flags = dict(migStrategy="none", failOnInitError=True, plugin=dict(deviceListStrategy=["envvar"],
                                                                    deviceIDStrategy="uuid"))
    config = dict(version="v1", flags=flags)
    if mode == PAIRED:
        config["sharing"] = dict(timeSlicing=dict(renameByDefault=True, failRequestsGreaterThanOne=True,
                                                  resources=[dict(name=pair.GPU, replicas=2)]))
        pair.check_plugin(config)
    return config


def values(mode, image, runtime_class):
    # This Chart renders repository:tag. Preserve the pinned digest after the version tag.
    _, digest = pilot._image(image)
    host = image.split("/", 1)[0]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*(?::[0-9]+)?", host) or ("." not in host and ":" not in host
                                                                      and host != "localhost"):
        raise ValueError("Expected an explicit registry")
    content = json.dumps(configuration(mode), sort_keys=True)
    # Chart-level strategy settings are also used to select the container capabilities.
    return dict(config=dict(default=mode, map={mode: content}, fallbackStrategies=["named"]),
                image=dict(repository=image.partition("@")[0], tag=f"v{VERSION}@{digest}"),
                runtimeClassName=dns_label(runtime_class), nodeSelector={LABEL: mode},
                gfd=dict(enabled=False), nfd=dict(enabled=False), migStrategy="none",
                deviceListStrategy="envvar", deviceIDStrategy="uuid", failOnInitError=True)


def _require(condition, field):
    if not condition:
        raise ValueError("Unexpected " + field)


def inspect(rows, expected):
    """Check the selected configuration and report extra workload requirements, without granting admission."""
    mode = expected["config"]["default"]
    image = expected["image"]["repository"] + ":" + expected["image"]["tag"]
    kinds = Counter(r["kind"] for r in rows)
    _require(kinds == dict(ServiceAccount=1, ConfigMap=1, ClusterRole=1, ClusterRoleBinding=1, DaemonSet=2),
             "resources for a pool without automatic discovery")
    cm, = (d for d in rows if d["kind"] == "ConfigMap")
    _require(cm["data"] == expected["config"]["map"], "device-plugin configuration")
    role, = (d for d in rows if d["kind"] == "ClusterRole")
    _require(role["rules"] == [dict(apiGroups=[""], resources=["nodes"], verbs=["get", "list", "watch"])],
             "node observation rules")
    pods = {}
    for ds in (d for d in rows if d["kind"] == "DaemonSet"):
        _require(ds["metadata"]["labels"]["helm.sh/chart"] == "nvidia-device-plugin-" + VERSION
                 and ds["metadata"]["namespace"] == cm["metadata"]["namespace"], "plugin Chart or namespace")
        spec = ds["spec"]["template"]["spec"]
        containers = spec["initContainers"] + spec["containers"]
        _require(all(c["image"] == image for c in containers)
                 and spec["runtimeClassName"] == expected["runtimeClassName"], "image or runtime class")
        name = "mps" if MPS in spec["nodeSelector"] else "plugin"
        pods[name] = spec
    daemon, mps = pods["plugin"], pods["mps"]
    _require(daemon["nodeSelector"] == {LABEL: mode} and mps["nodeSelector"] == {LABEL: mode, MPS: "true"},
             "GPU pool or MPS selector")
    volumes = pilot._index(daemon["volumes"], "name")
    _require(volumes["available-configs"]["configMap"] == {"name": cm["metadata"]["name"]}
             and volumes["config"].get("emptyDir") == {}, "plugin configuration volumes")
    init, = daemon["initContainers"]
    manager, plugin = daemon["containers"]
    for container in (init, manager, plugin):
        mounts = pilot._index(container["volumeMounts"], "name")
        for key in ("config", "available-configs"):
            _require(mounts[key] == dict(name=key, mountPath="/" + key), "plugin configuration mount")
        env = {k: v.get("value") for k, v in pilot._index(container["env"], "name").items()}
        is_plugin = container is plugin
        required = (dict(MIG_STRATEGY="none", DEVICE_LIST_STRATEGY="envvar", DEVICE_ID_STRATEGY="uuid",
                         FAIL_ON_INIT_ERROR="true", CONFIG_FILE="/config/config.yaml") if is_plugin else
                    dict(NODE_LABEL=LABEL, DEFAULT_CONFIG=mode, CONFIG_FILE_SRCDIR="/available-configs",
                         CONFIG_FILE_DST="/config/config.yaml"))
        _require(container["command"] == (["nvidia-device-plugin"] if is_plugin else ["config-manager"])
                 and not container.get("args") and required.items() <= env.items(), "plugin command or selection")
        security = container.get("securityContext", {})
        _require(not security.get("privileged") and not security.get("capabilities", {}).get("add"),
                 "extra plugin privileges")
    return dict(mode=mode, version=VERSION, image=image, selector=daemon["nodeSelector"],
                mps=dict(selector=mps["nodeSelector"], host_pid=mps.get("hostPID", False),
                         privileged_containers=sum(c.get("securityContext", {}).get("privileged") is True
                                                   for c in mps["initContainers"] + mps["containers"])),
                node_verified=False, image_verified=False, admission=False, deployed=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--image", help="Device-plugin repository@sha256:... from the approved image inventory")
    parser.add_argument("--runtime-class", default="nvidia")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--config-only", action="store_true", help="Emit only the plugin v1 config for offline checks")
    output.add_argument("--rendered", nargs=2, metavar=("FILE", "SHA256"), help="Inspect a pinned Helm render")
    args = parser.parse_args(argv)
    if args.config_only:
        result = configuration(args.mode)
    else:
        if not args.image:
            parser.error("--image is required for Helm values or render checks")
        try:
            result = values(args.mode, args.image, args.runtime_class)
            if args.rendered:
                result = inspect(pilot._documents(*args.rendered), result)
                result["rendered_sha256"] = args.rendered[1]
        except (KeyError, IndexError, AttributeError, TypeError, ValueError, OSError, RecursionError, yaml.YAMLError):
            parser.error("Check the digest-pinned image, runtime class, Chart, selectors and plugin configuration")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
