"""Local GPU pool planning with synthetic inputs. No plugin, cluster or GPU is needed."""

from hashlib import sha256
import json

import pytest
import yaml

from scripts.dev import check_gpu_pair, plan_gpu_plugin as plugin


IMAGE = "registry.example.test:5000/mirror/plugin@sha256:" + "9" * 64


@pytest.mark.parametrize("mode", ["exclusive", "paired-time-slicing"])
def test_config_matches_helm_values_and_resource_contract(mode, capsys):
    plugin.main(["--mode", mode, "--config-only"])
    actual = json.loads(capsys.readouterr().out)
    plugin.main(["--mode", mode, "--image", IMAGE, "--runtime-class", "site-runtime"])
    values = json.loads(capsys.readouterr().out)
    assert values["runtimeClassName"] == "site-runtime"
    assert values["image"] == dict(repository="registry.example.test:5000/mirror/plugin",
                                   tag="v0.20.2@sha256:" + "9" * 64)
    assert values["nodeSelector"] == {"nvidia.com/device-plugin.config": mode}
    assert not values["gfd"]["enabled"] and not values["nfd"]["enabled"]
    assert list(values["config"]["map"]) == [values["config"]["default"]] == [mode]
    assert json.loads(values["config"]["map"][mode]) == actual
    assert values["deviceListStrategy"] == "envvar" and values["migStrategy"] == "none"
    if mode == plugin.PAIRED:
        check_gpu_pair.check_plugin(actual)
    else:
        assert "sharing" not in actual
        with pytest.raises(ValueError):
            check_gpu_pair.check_plugin(actual)


@pytest.mark.parametrize("flags", [
    [], ["--image", "registry.example.test/plugin:latest"], ["--image", IMAGE.split("/", 1)[1]],
    ["--image", IMAGE.replace("registry.", "user@registry.")], ["--image", IMAGE[:-1]],
    ["--image", IMAGE, "--runtime-class", "wrong/class"], ["--image", "https://" + IMAGE],
])
def test_no_implicit_download_or_unsafe_image_reference(flags, capsys):
    with pytest.raises(SystemExit) as stopped:
        plugin.main(["--mode", "exclusive", *flags])
    out = capsys.readouterr()
    assert stopped.value.code == 2 and not out.out and "user@" not in out.err


def _render():
    mode = "paired-time-slicing"
    values = plugin.values(mode, IMAGE, "nvidia")
    image = "registry.example.test:5000/mirror/plugin:v0.20.2@sha256:" + "9" * 64
    common = dict(NODE_LABEL="nvidia.com/device-plugin.config", DEFAULT_CONFIG=mode,
                  CONFIG_FILE_SRCDIR="/available-configs", CONFIG_FILE_DST="/config/config.yaml")
    strategy = dict(CONFIG_FILE="/config/config.yaml", DEVICE_LIST_STRATEGY="envvar", DEVICE_ID_STRATEGY="uuid",
                    MIG_STRATEGY="none", FAIL_ON_INIT_ERROR="true")

    def container(name, command, env):
        return dict(name=name, command=[command], image=image, env=[dict(name=k, value=v) for k, v in env.items()],
                    volumeMounts=[dict(name=k, mountPath="/" + k) for k in ("config", "available-configs")])

    def daemon(name, selector, init, containers, **extra):
        meta = dict(name=name, namespace="fixture", labels={"helm.sh/chart": "nvidia-device-plugin-0.20.2"})
        pod = dict(nodeSelector=selector, runtimeClassName="nvidia", initContainers=init, containers=containers, **extra)
        return dict(kind="DaemonSet", metadata=meta, spec=dict(template=dict(spec=pod)))

    selector = values["nodeSelector"]
    ds = daemon("gpu", selector, [container("init", "config-manager", common)],
                [container("watch", "config-manager", common), container("gpu", "nvidia-device-plugin", strategy)],
                volumes=[dict(name="available-configs", configMap=dict(name="modes")), dict(name="config", emptyDir={})])
    mps = daemon("mps", {**selector, "nvidia.com/mps.capable": "true"}, [],
                 [dict(name="mps", image=image, securityContext={"privileged": True})], hostPID=True)
    config = dict(kind="ConfigMap", metadata=dict(name="modes", namespace="fixture"), data=values["config"]["map"])
    role = dict(kind="ClusterRole", rules=[dict(apiGroups=[""], resources=["nodes"], verbs=["get", "list", "watch"])])
    return [config, ds, mps, role, dict(kind="ServiceAccount"), dict(kind="ClusterRoleBinding")]


def test_review_is_offline_and_exposes_the_separate_mps_workload(tmp_path, capsys):
    path = tmp_path / "rendered.yaml"
    path.write_text(yaml.safe_dump_all(_render()))
    digest = sha256(path.read_bytes()).hexdigest()
    args = ["--mode", "paired-time-slicing", "--image", IMAGE, "--rendered", str(path)]
    plugin.main([*args, digest])
    report = json.loads(capsys.readouterr().out)
    assert report["rendered_sha256"] == digest
    assert report["mps"]["privileged_containers"] == 1 and report["mps"]["host_pid"]
    assert report["mps"]["selector"]["nvidia.com/mps.capable"] == "true"
    assert all(report[k] is False for k in ("node_verified", "image_verified", "admission", "deployed"))
    path.write_text(path.read_text() + "\n")
    with pytest.raises(SystemExit):
        plugin.main([*args, digest])
    assert not capsys.readouterr().out


@pytest.mark.parametrize("change", ["mode", "selector", "mps", "mount", "image", "strategy", "privilege",
                                    "rules", "additional", "unrelated"])
def test_drift_in_configuration_or_injected_workload_is_rejected(change):
    rows = _render()
    config, ds, mps, role = rows[:4]
    pod = ds["spec"]["template"]["spec"]
    if change == "mode":
        config["data"]["paired-time-slicing"] = json.dumps(plugin.configuration("exclusive"))
    elif change == "selector":
        pod["nodeSelector"]["nvidia.com/device-plugin.config"] = "exclusive"
    elif change == "mps":
        mps["spec"]["template"]["spec"]["nodeSelector"]["nvidia.com/mps.capable"] = "false"
    elif change == "mount":
        pod["initContainers"][0]["volumeMounts"][0]["subPath"] = "old"
    elif change == "image":
        pod["containers"][1]["image"] = IMAGE[:-1] + "0"
    elif change == "strategy":
        pod["containers"][1]["env"][1]["value"] = "volume-mounts"
    elif change == "privilege":
        pod["containers"][0]["securityContext"] = dict(capabilities=dict(add=["SYS_ADMIN"]))
    elif change == "rules":
        role["rules"][0]["verbs"].append("update")
    elif change == "additional":
        rows.append(dict(kind="Job"))
    else:
        pod["volumes"][0]["configMap"]["name"] = "other"
    with pytest.raises(ValueError):
        plugin.inspect(rows, plugin.values("paired-time-slicing", IMAGE, "nvidia"))
