"""Lossless HDF5 export and explicitly mapped offline robomimic datasets.

No controller conversion or simulator replay is implied by an export. In
particular, dense multi-command trajectories are not flattened into actions.
"""
from __future__ import annotations

import errno
import importlib.util
import json
import os
from contextlib import contextmanager
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Literal
import tempfile
import time
import uuid
import zipfile

import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_json
from local_platform.data_assets.manifest import read_manifest
from local_platform.native.content import canonical, digest, safe_path
from local_platform.native.processes import OwnedProcesses
from local_platform.worker_resources import cpu_lease
from .export_identity import code_identity as export_code_identity, verify_code_identity
from local_platform.native.environment import allowed_environment

def lerobot_python():
    return Path(os.environ.get("SIM_PLATFORM_LEROBOT_PYTHON", str(
        Path(__file__).resolve().parents[2] / ".runtimes/envs/lerobot-export/bin/python")))


def _image_link_cycle(root, reader):
    """Prove a repeated link during resolution without following a target outside the image."""
    pending = reader.relative_to(root).parts
    root = root.resolve(strict=True)
    current, visited = root, set()
    while pending:
        part, *rest = pending
        pending = tuple(rest)
        if part == "..":
            if current == root:
                return False
            current = current.parent
            continue
        current = current / part
        if not current.is_symlink():
            continue
        state = (current, pending)
        if state in visited:
            return True
        if len(visited) >= 40:
            return False
        visited.add(state)
        target = current.readlink()
        current = current.parent
        if target.is_absolute():
            if not target.is_relative_to(root):
                return False
            target, current = target.relative_to(root), root
        pending = target.parts + pending
    return False


def reader_capabilities(context):
    from local_platform.cluster_execution.pod import image_python
    unavailable = {"available": False, "version": "0.4.4"}
    python = context.runtime_root / ".runtimes/envs/lerobot-export/bin/python"
    try:
        installed = stat.S_ISREG(python.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        installed = False
    except OSError as exc:
        if exc.errno != errno.ELOOP:
            raise
        info = {**unavailable, "reason": "登记的 LeRobot 解释器路径含符号链接循环或超过解析上限"}
        if _image_link_cycle(context.runtime_root, python):
            info["probe_outcome"] = "interpreter_symlink_loop"
        return info
    if not installed:
        missing = {**unavailable, "reason": "当前 CPU 镜像未安装登记的 LeRobot 导出环境"}
        if python.resolve().is_relative_to(context.runtime_root.resolve()):
            missing["probe_outcome"] = "interpreter_missing"
        return missing
    command = [image_python(str(python), context), "-B", "-m", "local_platform.generation.lerobot_export", "--check-runtime"]
    with tempfile.TemporaryDirectory(prefix="reader-cache-", dir=context.output) as cache:
        env = allowed_environment(context.environment, HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                                  HF_HOME=cache, PYTHONDONTWRITEBYTECODE="1")
        env.pop("PYTHONPATH", None)
        checked = subprocess.run(command, cwd=context.runtime_root, env=env, stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=60, text=True)
    if checked.returncode < 0:
        raise RuntimeError(f"LeRobot 读写环境检查进程因信号 {-checked.returncode} 退出")
    if checked.returncode:
        result = {**unavailable, "reason": "CPU 镜像中的锁定 LeRobot 官方读写环境未通过加载检查"}
        if checked.returncode == 3:
            result["probe_outcome"] = "reader_incompatible"
        return result
    if json.loads(checked.stdout) != {"lerobot_version": "0.4.4", "format_version": "v3.0"}:
        raise ValueError("目标镜像返回的官方导出版本不符")
    return {"available": True, "version": "0.4.4", "format_version": "v3.0"}


class ExportCleanupPending(HTTPException):
    """The writer's process tree is not confirmed gone, so its workspace must stay."""

    def __init__(self):
        super().__init__(503, "LeRobot 导出进程尚未确认退出；已保留其工作目录，回收完成前不释放容量")


@contextmanager
def _export_workspace(parent):
    """A private workspace, kept only while its writer's cleanup is unconfirmed.

    The supervisor writes its cleanup receipt next to the process registry here;
    deleting the directory first would leave it retrying forever with the lease.
    """
    work = Path(tempfile.mkdtemp(prefix="lerobot-", dir=parent))
    try:
        yield work
    except ExportCleanupPending:
        raise
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    shutil.rmtree(work)


def _run_lerobot(command, work, environment, lease, log, *, cancelled, max_wall_seconds):
    """Retain CPU ownership until the writer and its process group are reaped."""
    deadline = time.monotonic() + max_wall_seconds
    owner = OwnedProcesses(work / "processes.json", context={"lease_id": lease.id})
    try:
        process = owner.start(command, cwd=Path(__file__).resolve().parents[2], env=environment,
                              stdout=log, pass_fds=lease.pass_fds)
        while process.poll() is None:
            lease.assert_current()
            if cancelled():
                raise HTTPException(503, "LeRobot 导出已取消，未发布文件")
            if time.monotonic() >= deadline:
                raise HTTPException(504, "LeRobot CPU 导出超时，未发布文件，可重试")
            time.sleep(.05)
        return process.returncode
    finally:
        try:
            owner.close()
        except BaseException as exc:
            raise ExportCleanupPending() from exc


def write_lerobot(directory, destination, *, lease, cancelled=lambda: False, max_wall_seconds=1800,
                  frozen_code_sha256=None):
    """Run the pinned official writer and reader outside the control environment."""
    python = lerobot_python()
    if not python.is_file():
        raise HTTPException(503, "请安装独立 LeRobot v3 导出环境，见 docs/lerobot-export.md")
    destination = Path(destination)
    if lease is None and frozen_code_sha256 is None:
        raise ValueError("A Pod export requires its frozen implementation identity")
    with _export_workspace(destination.parent) as work:
        code_sha256 = export_code_identity() if frozen_code_sha256 is None else frozen_code_sha256
        verify_code_identity(code_sha256)
        env = allowed_environment(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                   HF_HOME=str(work / "cache"), HF_LEROBOT_HOME=str(work / "cache"),
                   PYTHONDONTWRITEBYTECODE="1", TOKENIZERS_PARALLELISM="false")
        env.pop("PYTHONPATH", None)
        command = [str(python.absolute()), "-B", "-m", "local_platform.generation.lerobot_export",
                   str(Path(directory).resolve()), str(work / "dataset"), "--code-sha256", code_sha256]
        with (work / "worker.log").open("w+") as log:
            if lease is None:
                # The Pod launcher owns the process group and reaps it on cancellation.
                returncode = subprocess.run(command, cwd=Path(__file__).resolve().parents[2], env=env,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=max_wall_seconds).returncode
            else:
                returncode = _run_lerobot(command, work, lease.child_environment(env), lease, log,
                                          cancelled=cancelled, max_wall_seconds=max_wall_seconds)
            if returncode:
                log.seek(max(0, log.tell() - 6000))
                raise ValueError("LeRobot 官方写入或读回失败：" + log.read())
        report = read_json(work / "dataset/provenance/export.json")
        if (report.get("verified") is not True or report.get("dataset_sha256") != read_manifest(directory)["sha256"]
                or report.get("export_code_sha256") != code_sha256):
            raise ValueError("LeRobot 导出读回证据不匹配")
        temporary = work / "dataset.zip"
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in sorted((work / "dataset").rglob("*")):
                if path.is_symlink():
                    raise ValueError("LeRobot writer returned a symbolic link")
                if path.is_file():
                    archive.write(path, path.relative_to(work / "dataset"))
        verify_code_identity(code_sha256)
        if lease is not None:
            lease.assert_current()
        temporary.replace(destination)
    return report


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["native_hdf5", "robomimic_hdf5", "lerobot_v3"] = "native_hdf5"
    action_key: str | None = Field(default=None, max_length=128)
    action_low: list[float] | None = Field(default=None, min_length=1, max_length=1024)
    action_high: list[float] | None = Field(default=None, min_length=1, max_length=1024)
    observation_keys: list[str] | None = Field(default=None, min_length=1, max_length=256)
    max_wall_seconds: int = Field(default=1800, ge=1, le=604800)


def _h5py():
    try:
        import h5py
        return h5py
    except ImportError as exc:
        raise HTTPException(503, "HDF5 导出需要控制面 h5py 依赖，请按依赖锁安装后重试") from exc


def export_options(directory, *, verify=False):
    manifest = read_manifest(directory)
    summary = manifest.get("export_summary")
    if verify:
        from local_platform.data_assets.export_summary import ExportSummary
        builder = ExportSummary()
        for metadata, arrays in iter_episodes(directory, manifest):
            builder.add(metadata, arrays)
        summary = builder.result()
    recorded = isinstance(summary, dict) and summary.get("schema_version") == "dataset-export-summary.v1"
    if not recorded:
        # Legacy manifests stay immutable. Episode JSON supplies field/profile
        # hints only; no arrays, timing inference or content-family validation.
        from local_platform.data_assets.export_summary import ExportSummary
        builder = ExportSummary()
        for entry in manifest["episodes"]:
            metadata = read_json(safe_path(directory, entry["path"]))
            if metadata.get("sha256") != entry["sha256"] or digest({k: v for k, v in metadata.items() if k != "sha256"}) != entry["sha256"]:
                raise ValueError("轨迹元数据与发布清单不一致")
            builder.add_metadata(metadata)
        summary = builder.result()
    return {"dataset_sha256": manifest["sha256"], "hdf5_available": importlib.util.find_spec("h5py") is not None,
            "verification_scope": "CURRENT_EXPORT_CHECK" if verify else "PUBLICATION_SUMMARY" if recorded else "METADATA_ONLY",
            "checked_at": manifest.get("created_at") if recorded and not verify else None,
            "lerobot_v3": {**summary["lerobot_v3"], "available": lerobot_python().is_file(), "version": "0.4.4",
                "preserves": "官方 v3 写入和逐帧读回；原始动作、T+1 观测、时间与来源另附原样数据"},
            "native_hdf5": {"supported": True, "preserves": "原始 T+1 观测、T 控制、特权状态与完整元数据"},
            "robomimic_hdf5": {**summary["robomimic_hdf5"], "offline_only": True, "requires_action_bounds": True,
                "limitation": "仅离线读取布局兼容；训练配置、动作逆变换和环境回放适配需独立验证"}}


def write_hdf5(directory, destination, request):
    """Validate each source episode and atomically write one bounded episode at a time."""
    h5py = _h5py()
    request = ExportRequest.model_validate(request).model_dump()
    if request["format"] == "lerobot_v3":
        raise ValueError("LeRobot v3 必须使用官方独立导出器")
    options = export_options(directory, verify=True)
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
                dones = np.zeros(metadata["T"], dtype=bool)
                dones[-1] = arrays["terminated"][-1] or arrays["truncated"][-1]
                episode.create_dataset("dones", data=dones)
                for key in ("rewards", "terminated", "truncated", "sim_time_ns"):
                    episode.create_dataset(key, data=arrays[key])
                if "success" in arrays:
                    episode.create_dataset("success", data=arrays["success"])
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
    def _export_lease(self, dataset_id, *, manifest_only=False):
        # Long CPU/file IO must not hold the generation supervisor's lock.
        # A short-lived reference prevents deletion until the reader finishes.
        if getattr(self, "domain_files", None) is not None:
            with self.records.database.dataset_access(dataset_id, exclusive=False):
                yield self.dataset_directory(dataset_id, manifest_only=manifest_only)
            return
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
        with self._export_lease(dataset_id, manifest_only=True) as directory:
            try:
                files = getattr(self, "domain_files", None)
                if files is not None:
                    manifest = read_manifest(directory)
                    summary = manifest.get("export_summary")
                    if not isinstance(summary, dict) or summary.get("schema_version") != "dataset-export-summary.v1":
                        for entry in manifest["episodes"]:
                            if not files.hydrate(safe_path(directory, entry["path"])):
                                raise ValueError("历史数据集缺少发布的轨迹元数据")
                options = export_options(directory)
            except (ValueError, OSError, KeyError) as exc:
                raise HTTPException(422, str(exc)) from exc
        cluster = getattr(self.manager, "cluster_execution", None)
        if cluster is None:
            return options
        info = options["lerobot_v3"]
        info["available"] = False
        if not info["supported"]:
            return options
        from local_platform.cluster_execution.kubernetes import temporary_api_failure
        from local_platform.execution_errors import AdmissionPaused, ClusterExecutionError, QueueFull
        try:
            profile = cluster.profile_for("cli.dataset_export", route="dataset_export")
            target_route = "dataset_export" if "dataset_export" in cluster.executor.configuration.routes else "cli.dataset_export"
            if cluster.profile_for("dataset.export_capabilities", route=target_route).sha256 != profile.sha256:
                raise ValueError("导出检查与执行使用的 CPU 镜像不同")
            if cluster.display_probes is not None:
                status, result = cluster.display_probes.observe("dataset_export_capabilities", "dataset.export_capabilities",
                    {}, route=target_route, start=True, max_age=300)
                info["check"] = status
                if result is None:
                    info["reason"] = status.get("error") or "正在检查 CPU 镜像中的官方导出环境"
                    return options
            else:
                from local_platform.cluster_execution.runner import RemoteWorkerRunner
                with RemoteWorkerRunner(cluster).run("dataset_export_capabilities", "reader-" + uuid.uuid4().hex,
                        "dataset.export_capabilities", {}, profile=profile, cancelled=self.stop.is_set) as verified:
                    result = verified.result
            if result.get("cluster") != {"image_digest": profile.image, "profile_sha256": profile.sha256}:
                raise ValueError("目标导出镜像与已封存的检查结果不符")
            info.update(result["lerobot_v3"])
        except ValueError as exc:
            info["reason"] = str(exc)
        except HTTPException as exc:
            if exc.status_code not in {429, 502, 503, 504}:
                raise
            info["reason"] = f"LeRobot 目标镜像检查暂不可用（HTTP {exc.status_code}）"
        except ClusterExecutionError as exc:
            transient = isinstance(exc, (AdmissionPaused, QueueFull)) or temporary_api_failure(exc)
            if type(exc) is not ClusterExecutionError and not transient:
                raise
            info["reason"] = "LeRobot 目标镜像检查暂不可用"
        return options

    def export_training_dataset(self, dataset_id, request, *, export_id=None):
        request = ExportRequest.model_validate(request).model_dump()
        with self._dataset_source(dataset_id, download=False) as (source, current_digest):
            exports = self.root / "exports"
            exports.mkdir(exist_ok=True)
            export_id = export_id or "export-" + uuid.uuid4().hex
            lerobot = request["format"] == "lerobot_v3"
            extension = ".zip" if lerobot else ".hdf5"
            path = exports / (export_id + extension)
            with cpu_lease(self.manager.compute_lock, 'dataset_export', export_id, cancel=self.stop) as lease:
                try:
                    if bool(getattr(lease, 'remote', False)) != isinstance(source, dict):
                        raise ValueError("数据集输入位置与导出执行环境不一致")
                    if getattr(lease, 'remote', False):
                        from .export_worker import code_identity
                        remote = lease.run('cli.dataset_export', {'request': {
                            'directory': {'$input': 'dataset'}, 'destination': {'$output': 'dataset' + extension},
                            'request': request, 'implementation_sha256': code_identity(),
                            'lerobot_code_sha256': export_code_identity() if lerobot else None},
                            'result_path': {'$output': 'response.json'}}, inputs=source,
                            timeout=request['max_wall_seconds'])
                        with remote:
                            response = remote.json('response.json', 32 * 1024**2)
                            if not response.get('ok') or response['result']['dataset_sha256'] != current_digest():
                                raise ValueError('远程导出与冻结数据集身份不一致')
                            remote.copy_file('dataset' + extension, path)
                            report = response['result']['report']
                    elif lerobot:
                        if any(request[key] is not None for key in ("action_key", "action_low", "action_high", "observation_keys")):
                            raise ValueError("LeRobot v3 不接受隐式字段筛选或动作变换")
                        report = write_lerobot(source, path, lease=lease, cancelled=self.stop.is_set,
                                              max_wall_seconds=request["max_wall_seconds"])
                    else:
                        write_hdf5(source, path, request)
                except (ValueError, OSError, KeyError) as exc:
                    raise HTTPException(422, str(exc)) from exc
                result = {"id": export_id, "dataset_id": dataset_id, "dataset_sha256": current_digest(),
                          "format": request["format"], "extension": extension, "size_bytes": path.stat().st_size,
                          "download_url": "/api/dataset-exports/" + export_id}
                if lerobot:
                    result["verification"] = {key: report[key] for key in
                        ("lerobot_version", "episodes", "frames", "verified", "camera_keys", "export_code_sha256")}
                lease.assert_current()
                if getattr(self, "domain_files", None) is None:
                    atomic_json(exports / (export_id + ".json"), result)
                else:
                    self.records.write(exports / (export_id + ".json"), result)
                return result

    def training_export_metadata(self, export_id):
        """Resolve the small export index without materializing its dataset bytes."""
        if not export_id.startswith("export-") or len(export_id) != 39 or any(char not in "0123456789abcdef" for char in export_id[7:]):
            raise HTTPException(404, "导出不存在")
        exports = self.root / "exports"
        index = safe_path(exports, export_id + ".json")
        files = getattr(self, "domain_files", None)
        if files is not None and self.records.exists(index):
            metadata = self.records.read(index)
        else:
            if files is not None and not files.hydrate(index) or not index.is_file():
                raise HTTPException(404, "导出不存在")
            metadata = read_json(index)
        extension = ".zip" if metadata["format"] == "lerobot_v3" else ".hdf5"
        path = safe_path(exports, export_id + extension)
        return path, metadata

    def training_export(self, export_id):
        path, metadata = self.training_export_metadata(export_id)
        files = getattr(self, "domain_files", None)
        if files is not None and not files.hydrate(path) or not path.is_file():
            raise HTTPException(404, "导出不存在")
        return path, metadata
