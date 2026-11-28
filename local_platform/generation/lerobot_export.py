"""Official LeRobot v3 writer/reader, loaded only by the CPU export worker.

No controller conversion is performed. Dense command dimensions stay dense;
privileged state never becomes a policy observation. Native artifacts accompany
the portable dataset to retain exact types, nanoseconds, T+1 and provenance.
"""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import argparse
import importlib.metadata
import json
from pathlib import Path
import shutil

import numpy as np

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_episode, read_manifest, source_fingerprint
from local_platform.native.content import digest, safe_path
from local_platform.generation.export_identity import verify_code_identity

LEROBOT_VERSION = "0.4.4"


from local_platform.data_assets.lerobot_schema import feature_mapping, nominal_fps


def training_instruction(metadata):
    if metadata["profile"].get("timing_mode") == "robotwin_official_capture":
        instructions = metadata.get("provenance", {}).get("episode_instructions")
        seen = instructions.get("seen") if isinstance(instructions, dict) else None
        if not isinstance(seen, list) or not seen or not all(isinstance(v, str) and v for v in seen):
            raise ValueError("RoboTwin episode lacks official seen instructions")
        return seen[0]
    return metadata["task_id"]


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
        frequency = nominal_fps(metadata["profile"], arrays["sim_time_ns"])
        if schema is not None and (schema != current or identity != profile or fps != frequency):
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
        schema, profile, fps = current, identity, frequency
    return manifest, schema[0], schema[1], fps


def official_reader():
    if importlib.metadata.version("lerobot") != LEROBOT_VERSION:
        raise ValueError("LeRobot 导出环境必须锁定为 " + LEROBOT_VERSION)
    from lerobot.datasets.lerobot_dataset import CODEBASE_VERSION, LeRobotDataset
    if CODEBASE_VERSION != "v3.0":
        raise ValueError("官方数据格式不是 LeRobot v3.0")
    return LeRobotDataset, CODEBASE_VERSION


def write_and_verify(directory, destination, *, expected_code_sha256):
    verify_code_identity(expected_code_sha256)
    LeRobotDataset, CODEBASE_VERSION = official_reader()
    import torch
    torch.set_num_threads(assigned_cpu_threads())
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
                writer.add_frame({**frame_values(arrays, step, features, mapping), "task": training_instruction(metadata)})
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
            if int(row["episode_index"]) != episode_index or int(row["frame_index"]) != step or row["task"] != training_instruction(metadata):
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
              "export_code_sha256": expected_code_sha256,
              "codebase_version": CODEBASE_VERSION, "dataset_sha256": manifest["sha256"],
              "episodes": len(episodes), "frames": total, "fps": fps,
              "timestamp_mode": "timestamp=frame_index/nominal_fps; actual time is native.sim_time_ns; no resampling",
              "camera_keys": [key for key, feature in features.items() if feature["dtype"] == "image"],
              "features": features, "mapping": mapping, "episode_provenance": episodes,
              "verified": True, "action_conversion": "none", "native_artifacts": "provenance/native"}
    verify_code_identity(expected_code_sha256)
    atomic_json(destination / "provenance" / "export.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, nargs="?")
    parser.add_argument("destination", type=Path, nargs="?")
    parser.add_argument("--code-sha256")
    parser.add_argument("--check-runtime", action="store_true")
    arguments = parser.parse_args()
    if arguments.check_runtime and not any((arguments.source, arguments.destination, arguments.code_sha256)):
        try:
            _, version = official_reader()
        except (ImportError, ValueError) as exc:
            parser.exit(3, str(exc) + "\n")
        print(json.dumps({"lerobot_version": LEROBOT_VERSION, "format_version": version}))
    elif not arguments.check_runtime and all((arguments.source, arguments.destination, arguments.code_sha256)):
        write_and_verify(arguments.source, arguments.destination, expected_code_sha256=arguments.code_sha256)
    else:
        parser.error("Use --check-runtime or supply source, destination and --code-sha256")
