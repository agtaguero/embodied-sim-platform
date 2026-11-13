"""Lossless HDF5 export and explicitly mapped offline robomimic datasets.

No controller conversion or simulator replay is implied by an export. In
particular, dense multi-command trajectories are not flattened into actions.
"""
from __future__ import annotations

import importlib.util
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
import subprocess
import tempfile
import threading
import uuid
import zipfile

import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .dataset import atomic_json, canonical, digest, iter_episodes, read_json, read_manifest, safe_path
from .lerobot_export import inspect_source

_LEROBOT_EXPORT_LOCK = threading.Lock()


def lerobot_python():
    return Path(os.environ.get("SIM_PLATFORM_LEROBOT_PYTHON", str(
        Path(__file__).resolve().parents[2] / ".runtimes/envs/lerobot-export/bin/python")))


def write_lerobot(directory, destination):
    """Run the pinned official writer and reader outside the control environment."""
    python = lerobot_python()
    if not python.is_file():
        raise HTTPException(503, "请安装独立 LeRobot v3 导出环境，见 docs/lerobot-export.md")
    inspect_source(directory)
    destination = Path(destination)
    # Serialize exports only; never occupy the GPU/evaluation scheduling lease.
    with _LEROBOT_EXPORT_LOCK, tempfile.TemporaryDirectory(prefix="lerobot-", dir=destination.parent) as work:
        work = Path(work)
        env = dict(os.environ, CUDA_VISIBLE_DEVICES="", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
                   MKL_NUM_THREADS="1", HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                   HF_HOME=str(work / "cache"), HF_LEROBOT_HOME=str(work / "cache"),
                   PYTHONDONTWRITEBYTECODE="1", TOKENIZERS_PARALLELISM="false")
        env.pop("PYTHONPATH", None)
        with (work / "worker.log").open("w+") as log:
            try:
                process = subprocess.run([str(python.absolute()), "-B", "-m", "local_platform.generation.lerobot_export",
                                          str(Path(directory).resolve()), str(work / "dataset")],
                                         cwd=Path(__file__).resolve().parents[2], env=env,
                                         stdout=log, stderr=subprocess.STDOUT, timeout=1800, check=False)
            except subprocess.TimeoutExpired as exc:
                raise HTTPException(504, "LeRobot CPU 导出超时，未发布文件，可重试") from exc
            if process.returncode:
                log.seek(max(0, log.tell() - 6000))
                raise ValueError("LeRobot 官方写入或读回失败：" + log.read())
        report = read_json(work / "dataset/provenance/export.json")
        if report.get("verified") is not True or report.get("dataset_sha256") != read_manifest(directory)["sha256"]:
            raise ValueError("LeRobot 导出读回证据不匹配")
        temporary = work / "dataset.zip"
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted((work / "dataset").rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(work / "dataset"))
        temporary.replace(destination)
    return report


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["native_hdf5", "robomimic_hdf5", "lerobot_v3"] = "native_hdf5"
    action_key: str | None = Field(default=None, max_length=128)
    action_low: list[float] | None = Field(default=None, min_length=1, max_length=1024)
    action_high: list[float] | None = Field(default=None, min_length=1, max_length=1024)
    observation_keys: list[str] | None = Field(default=None, min_length=1, max_length=256)


def _h5py():
    try:
        import h5py
        return h5py
    except ImportError as exc:
        raise HTTPException(503, "HDF5 导出需要控制面 h5py 依赖，请按依赖锁安装后重试") from exc


def export_options(directory):
    manifest = read_manifest(directory)
    profiles, descriptors, reasons = {}, None, []
    commands = None
    for metadata, arrays in iter_episodes(directory):
        profiles[digest(metadata["profile"])] = metadata["profile"]
        schema = {key: {"shape": list(value.shape[1:]), "dtype": str(value.dtype)}
                  for key, value in arrays.items() if key.startswith(("obs__", "command__"))}
        if descriptors is not None and descriptors != schema:
            reasons.append("轨迹的观测或控制数组结构不一致")
        descriptors = schema
        keys = [key for key in arrays if key.startswith("command__")]
        commands = keys
        if len(keys) != 1 or arrays[keys[0]].ndim != 2 or arrays[keys[0]].dtype.kind not in "if":
            reasons.append("robomimic 离线布局只接受单个二维数值动作；密集控制可用原样 HDF5 或保留原维度的 LeRobot v3")
        profile = metadata["profile"]
        if not all(profile.get(key) for key in ("robot_id", "control_mode")) or not isinstance(profile.get("command_fields"), dict):
            reasons.append("动作映射缺少 robot_id、control_mode 或 command_fields 语义")
        elif len(keys) == 1:
            fields = profile["command_fields"]
            field = fields.get(keys[0], fields.get(keys[0].removeprefix("command__"), {}))
            if not isinstance(field, dict) or not field.get("units"):
                reasons.append("动作字段必须声明单位")
    if not manifest["episodes"]:
        reasons.append("空数据集不能导出为训练样本")
    if len(profiles) > 1:
        reasons.append("不同 profile 不能拼接为同一 robomimic 训练数据集")
    available = importlib.util.find_spec("h5py") is not None
    lerobot_reasons = []
    try:
        inspect_source(directory)
    except ValueError as exc:
        lerobot_reasons.append(str(exc))
    return {"dataset_sha256": manifest["sha256"], "hdf5_available": available,
            "lerobot_v3": {"supported": not lerobot_reasons, "available": lerobot_python().is_file(),
                           "version": "0.4.4", "reasons": lerobot_reasons,
                           "preserves": "官方 v3 写入和逐帧读回；原始动作、T+1 观测、时间与来源另附原样数据"},
            "native_hdf5": {"supported": True, "preserves": "原始 T+1 观测、T 控制、特权状态与完整元数据"},
            "robomimic_hdf5": {"supported": not reasons, "reasons": sorted(set(reasons)),
                                "offline_only": True, "requires_action_bounds": True,
                                "action_keys": commands or [], "fields": descriptors or {},
                                "profiles": list(profiles.values()),
                                "limitation": "仅离线读取布局兼容；训练配置、动作逆变换和环境回放适配需独立验证"}}


def write_hdf5(directory, destination, request):
    """Validate each source episode and atomically write one bounded episode at a time."""
    h5py = _h5py()
    request = ExportRequest.model_validate(request).model_dump()
    if request["format"] == "lerobot_v3":
        raise ValueError("LeRobot v3 必须使用官方独立导出器")
    options = export_options(directory)
    mapped = request["format"] == "robomimic_hdf5"
    if mapped and not options["robomimic_hdf5"]["supported"]:
        raise ValueError("；".join(options["robomimic_hdf5"]["reasons"]))
    if not mapped and any(request[key] is not None for key in ("action_key", "action_low", "action_high", "observation_keys")):
        raise ValueError("原样 HDF5 不接受字段筛选或动作变换")
    low, high = None, None
    if mapped:
        if request["action_key"] not in options["robomimic_hdf5"]["action_keys"]:
            raise ValueError("必须显式选择实际 command__ 动作字段")
        low, high = np.asarray(request["action_low"], dtype=np.float64), np.asarray(request["action_high"], dtype=np.float64)
        dimension = options["robomimic_hdf5"]["fields"][request["action_key"]]["shape"]
        if list(low.shape) != dimension or low.shape != high.shape or not np.isfinite(low).all() or not np.isfinite(high).all() or not (high > low).all():
            raise ValueError("每个动作维度必须提供有限且严格递增的实际控制上下界")
        with np.errstate(over="ignore"):
            if not np.isfinite(high - low).all():
                raise ValueError("动作上下界跨度超出数值精度")
        keys = request["observation_keys"]
        fields = options["robomimic_hdf5"]["fields"]
        if not keys or len(keys) != len(set(keys)) or any(not key.startswith("obs__") or key not in fields for key in keys):
            raise ValueError("必须显式选择不重复的 obs__ 观测字段，不能引入特权状态")
    manifest = read_manifest(directory)
    destination = Path(destination)
    temporary = destination.with_name(destination.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with h5py.File(temporary, "w") as output:
            output.attrs["schema_version"] = "local-generation-export.v1"
            output.attrs["format"] = request["format"]
            output.attrs["manifest_json"] = canonical(manifest).decode()
            output.attrs["export_request_json"] = canonical(request).decode()
            data = output.create_group("data")
            masks = {"train": [], "valid": [], "test": []}
            total = 0
            for index, (metadata, arrays) in enumerate(iter_episodes(directory, manifest)):
                name = f"demo_{index}"
                episode = data.create_group(name)
                episode.attrs["num_samples"] = metadata["T"]
                episode.attrs["metadata_json"] = canonical(metadata).decode()
                total += metadata["T"]
                masks[{"TRAIN": "train", "DEV": "valid", "TEST": "test"}[metadata["split"]]].append(name.encode())
                if not mapped:
                    for key, value in arrays.items():
                        episode.create_dataset(key, data=value, compression="gzip", shuffle=True)
                    continue
                action = arrays[request["action_key"]].astype(np.float64)
                if (action < low).any() or (action > high).any():
                    raise ValueError("实际动作超出声明上下界；导出拒绝裁剪或改变命令")
                normalized = 2 * ((action - low) / (high - low)) - 1
                if not np.isfinite(normalized).all():
                    raise ValueError("动作归一化产生非有限数值")
                episode.create_dataset("actions", data=normalized, compression="gzip")
                for key in request["observation_keys"]:
                    episode.create_dataset("obs/" + key.removeprefix("obs__"), data=arrays[key][:-1], compression="gzip")
                    episode.create_dataset("next_obs/" + key.removeprefix("obs__"), data=arrays[key][1:], compression="gzip")
                episode.create_dataset("dones", data=np.logical_or(arrays["terminated"], arrays["truncated"]))
                for key in ("rewards", "terminated", "truncated", "sim_time_ns"):
                    episode.create_dataset(key, data=arrays[key])
                # Keep privileged state and original controls separate from policy input.
                for key, value in arrays.items():
                    if key.startswith(("command__", "state__")):
                        episode.create_dataset("native/" + key, data=value, compression="gzip")
            data.attrs["total"] = total
            if mapped:
                data.attrs["env_args"] = json.dumps({"env_name": manifest.get("task_id"), "type": None, "env_kwargs": {},
                                                    "offline_only": True, "requires_custom_env_adapter": True})
                data.attrs["action_mapping_json"] = canonical({"key": request["action_key"], "low": low.tolist(), "high": high.tolist(),
                                                               "inverse": "native = low + (normalized + 1) * (high - low) / 2",
                                                               "clipping": False}).decode()
            mask = output.create_group("mask")
            for split, names in masks.items():
                mask.create_dataset(split, data=np.asarray(names, dtype="S"))
            output.flush()
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


class DatasetExportMixin:
    @contextmanager
    def _export_lease(self, dataset_id):
        # Long CPU/file IO must not hold the generation supervisor's lock.
        # A short-lived reference prevents deletion until the reader finishes.
        with self.lock:
            directory = self.dataset_directory(dataset_id)
            if not hasattr(self, "_export_leases"):
                self._export_leases = {}
            self._export_leases[dataset_id] = self._export_leases.get(dataset_id, 0) + 1
        try:
            yield directory
        finally:
            with self.lock:
                self._export_leases[dataset_id] -= 1
                if not self._export_leases[dataset_id]:
                    del self._export_leases[dataset_id]

    def dataset_export_options(self, dataset_id):
        with self._export_lease(dataset_id) as directory:
            try:
                return export_options(directory)
            except (ValueError, OSError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc

    def export_training_dataset(self, dataset_id, request):
        request = ExportRequest.model_validate(request).model_dump()
        with self._export_lease(dataset_id) as directory:
            exports = self.root / "exports"
            exports.mkdir(exist_ok=True)
            export_id = "export-" + uuid.uuid4().hex
            lerobot = request["format"] == "lerobot_v3"
            extension = ".zip" if lerobot else ".hdf5"
            path = exports / (export_id + extension)
            try:
                if lerobot:
                    if any(request[key] is not None for key in ("action_key", "action_low", "action_high", "observation_keys")):
                        raise ValueError("LeRobot v3 不接受隐式字段筛选或动作变换")
                    report = write_lerobot(directory, path)
                else:
                    write_hdf5(directory, path, request)
            except (ValueError, OSError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc
            result = {"id": export_id, "dataset_id": dataset_id, "dataset_sha256": self.dataset(dataset_id)["sha256"],
                      "format": request["format"], "extension": extension, "size_bytes": path.stat().st_size,
                      "download_url": "/api/dataset-exports/" + export_id}
            if lerobot:
                result["verification"] = {key: report[key] for key in ("lerobot_version", "episodes", "frames", "verified", "camera_keys")}
            atomic_json(exports / (export_id + ".json"), result)
            return result

    def training_export(self, export_id):
        if not export_id.startswith("export-") or len(export_id) != 39 or any(char not in "0123456789abcdef" for char in export_id[7:]):
            raise HTTPException(404, "导出不存在")
        exports = self.root / "exports"
        index = safe_path(exports, export_id + ".json")
        if not index.is_file():
            raise HTTPException(404, "导出不存在")
        metadata = read_json(index)
        extension = ".zip" if metadata["format"] == "lerobot_v3" else ".hdf5"
        path = safe_path(exports, export_id + extension)
        if not path.is_file():
            raise HTTPException(404, "导出不存在")
        return path, metadata
