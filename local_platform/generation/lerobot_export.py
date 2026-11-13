"""Official LeRobot v3 writer/reader, loaded only by the CPU export worker.

No controller conversion is performed. Dense command dimensions stay dense;
privileged state never becomes a policy observation. Native artifacts accompany
the portable dataset to retain exact types, nanoseconds, T+1 and provenance.
"""
from __future__ import annotations

import argparse
import importlib.metadata
from pathlib import Path
import shutil

import numpy as np

from .dataset import (atomic_json, digest, iter_episodes, read_episode, read_manifest, safe_path,
                      source_fingerprint)

LEROBOT_VERSION = "0.4.4"


def feature_mapping(arrays):
    features, mapping = {}, {}
    commands = [key for key in arrays if key.startswith("command__")]
    for key, values in arrays.items():
        shape = tuple(values.shape[1:]) or (1,)
        image = key.startswith("obs__") and values.dtype == np.uint8 and len(shape) == 3 and shape[-1] == 3
        if key.startswith("obs__"):
            name = "observation." + ("images." if image else "") + key[5:]
        elif key.startswith("command__"):
            name = "action" if len(commands) == 1 else "action." + key[9:]
        elif key.startswith("state__"):
            name = "privileged_state." + key[7:]
        else:
            name = "native." + key
        if name in features or "next." + name in features:
            raise ValueError("原始字段映射到重复的 LeRobot 名称")
        # LeRobot statistics subtract quantiles; boolean features use a lossless
        # uint8 view, with their original dtype retained in the mapping/native NPZ.
        dtype = "image" if image else "uint8" if values.dtype.kind == "b" else str(values.dtype)
        features[name] = {"dtype": dtype, "shape": shape,
                          "names": ["height", "width", "channels"] if image else None}
        mapping[name] = {"key": key, "offset": 0, "source_dtype": str(values.dtype)}
        if key.startswith(("obs__", "state__")) or key == "sim_time_ns":
            next_name = "next." + name
            features[next_name] = dict(features[name])
            mapping[next_name] = {"key": key, "offset": 1, "source_dtype": str(values.dtype)}
    return features, mapping


def frame_values(arrays, step, features, mapping):
    result = {}
    for name, spec in mapping.items():
        value = arrays[spec["key"]][step + spec["offset"]]
        feature = features[name]
        result[name] = (np.asarray(value).copy() if feature["dtype"] == "image" else
                        np.asarray(value, dtype=feature["dtype"]).reshape(feature["shape"]))
    return result


def inspect_source(directory):
    manifest = read_manifest(directory)
    if manifest.get("status") not in {"READY", "PARTIAL"} or not manifest["episodes"]:
        raise ValueError("LeRobot v3 需要已发布的非空合格数据集")
    schema, profile, fps = None, None, None
    families = {}
    for metadata, arrays in iter_episodes(directory, manifest):
        if not metadata["quality"].get("accepted") or metadata["quality"].get("native_success") is not True:
            raise ValueError("LeRobot v3 仅发布通过质检且原生成功的轨迹")
        current = feature_mapping(arrays)
        identity = digest(metadata["profile"])
        nominal_fps = max(1, round(1e9 / float(np.median(np.diff(arrays["sim_time_ns"])))))
        if schema is not None and (schema != current or identity != profile or fps != nominal_fps):
            raise ValueError("LeRobot v3 导出要求一致的字段、机器人控制规格及标称采样频率")
        if not metadata["profile"].get("robot_id") or not metadata["profile"].get("control_mode") or not metadata["profile"].get("command_fields"):
            raise ValueError("LeRobot v3 缺少机器人、控制方式或动作字段语义")
        # Both declared ancestry and content survive container/episode renames.
        for family in (metadata.get("source_family_id"), source_fingerprint(metadata, arrays)):
            if not family:
                continue
            if family in families and families[family] != metadata["split"]:
                raise ValueError("同源轨迹不能跨训练、验证或测试划分")
            families[family] = metadata["split"]
        schema, profile, fps = current, identity, nominal_fps
    return manifest, schema[0], schema[1], fps


def write_and_verify(directory, destination):
    if importlib.metadata.version("lerobot") != LEROBOT_VERSION:
        raise ValueError("LeRobot 导出环境必须锁定为 " + LEROBOT_VERSION)
    from lerobot.datasets.lerobot_dataset import CODEBASE_VERSION, LeRobotDataset
    import torch

    if CODEBASE_VERSION != "v3.0":
        raise ValueError("官方数据格式不是 LeRobot v3.0")
    torch.set_num_threads(1)
    manifest, features, mapping, fps = inspect_source(directory)
    first_metadata, _ = next(iter_episodes(directory, manifest))
    destination = Path(destination)
    writer = LeRobotDataset.create("local/" + manifest["id"], fps=fps, features=features,
                                   root=destination, robot_type=first_metadata["profile"]["robot_id"],
                                   use_videos=False, image_writer_processes=0, image_writer_threads=0)
    episodes, total = [], 0
    try:
        for metadata, arrays in iter_episodes(directory, manifest):
            for step in range(metadata["T"]):
                writer.add_frame({**frame_values(arrays, step, features, mapping), "task": metadata["task_id"]})
            writer.save_episode()
            episodes.append({"episode_index": len(episodes), "metadata": metadata,
                             "source_fingerprint": source_fingerprint(metadata, arrays)})
            total += metadata["T"]
    finally:
        writer.finalize()
    reader = LeRobotDataset("local/" + manifest["id"], root=destination, download_videos=False)
    if reader.num_episodes != len(episodes) or len(reader) != total or reader.meta.info["codebase_version"] != "v3.0":
        raise ValueError("官方 LeRobot 读回的 episode/帧数/版本不一致")
    parquet = reader.hf_dataset.with_format(None)
    cursor = 0
    for episode_index, (metadata, arrays) in enumerate(iter_episodes(directory, manifest)):
        for step in range(metadata["T"]):
            row = reader[cursor]
            raw = parquet[cursor]
            if int(row["episode_index"]) != episode_index or int(row["frame_index"]) != step or row["task"] != metadata["task_id"]:
                raise ValueError("官方 LeRobot 读回的轨迹、帧序或任务不一致")
            np.testing.assert_allclose(float(row["timestamp"]), step / fps, rtol=1e-6, atol=1e-7)
            for name, expected in frame_values(arrays, step, features, mapping).items():
                actual = row[name].numpy()
                if features[name]["dtype"] == "image":
                    actual = np.rint(actual.transpose(1, 2, 0) * 255).astype(np.uint8)
                else:
                    np.testing.assert_array_equal(np.asarray(raw[name], dtype=expected.dtype).reshape(expected.shape),
                                                  expected, err_msg="parquet: " + name)
                # Official transform casts Python floating point lists to the
                # torch default dtype. Check its expected representation here;
                # exact source dtype/values remain in the bundled native data.
                # The official HF schema uses Value (a scalar) for shape (1,).
                if expected.shape == (1,) and actual.shape == ():
                    expected = expected.reshape(())
                if actual.shape != expected.shape:
                    raise ValueError("官方 LeRobot 读回维度不一致：" + name)
                expected = expected.astype(actual.dtype)
                np.testing.assert_array_equal(actual, expected, err_msg=name)
            cursor += 1
    native = destination / "provenance" / "native"
    native.mkdir(parents=True)
    shutil.copyfile(Path(directory) / "manifest.json", native / "manifest.json")
    for entry in manifest["episodes"]:
        metadata, _ = read_episode(directory, entry["path"])
        for relative in (entry["path"], metadata["array_file"]):
            target = safe_path(native, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(safe_path(directory, relative), target)
    # Re-read native sidecars too, detecting source changes during copying.
    for _ in iter_episodes(native):
        pass
    report = {"schema_version": "local-lerobot-export.v1", "lerobot_version": LEROBOT_VERSION,
              "codebase_version": CODEBASE_VERSION, "dataset_sha256": manifest["sha256"],
              "episodes": len(episodes), "frames": total, "fps": fps,
              "timestamp_mode": "timestamp=frame_index/nominal_fps; actual time is native.sim_time_ns; no resampling",
              "camera_keys": [key for key, feature in features.items() if feature["dtype"] == "image"],
              "features": features, "mapping": mapping, "episode_provenance": episodes,
              "verified": True, "action_conversion": "none", "native_artifacts": "provenance/native"}
    atomic_json(destination / "provenance" / "export.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    arguments = parser.parse_args()
    write_and_verify(arguments.source, arguments.destination)
