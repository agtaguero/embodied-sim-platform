"""Bounded inspection of a platform-produced, provenance-bearing LeRobot ZIP."""
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
from zipfile import ZipFile

MAX_ARCHIVE_BYTES = 128 * 1024**2
MAX_EXPANDED_BYTES = 512 * 1024**2


def inventory(archive):
    if not 0 < Path(archive).stat().st_size <= MAX_ARCHIVE_BYTES:
        raise ValueError("最小训练 ZIP 必须不超过 128 MiB")
    with ZipFile(archive) as zipped:
        entries = zipped.infolist()
        names = [entry.filename for entry in entries]
        if len(entries) > 2048 or len(set(names)) != len(names):
            raise ValueError("训练 ZIP 文件数超限或路径重复")
        for entry in entries:
            name = PurePosixPath(entry.filename)
            mode = entry.external_attr >> 16
            if (not entry.filename or name.is_absolute() or ".." in name.parts
                    or "\\" in entry.filename or "\x00" in entry.filename
                    or name.as_posix().rstrip("/") != entry.filename.rstrip("/")
                    or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}
                    or entry.flag_bits & 1):
                raise ValueError("训练 ZIP 含不安全路径、特殊文件或加密条目")
        if sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES:
            raise ValueError("训练 ZIP 展开大小超过 512 MiB")
        required = ("provenance/export.json", "meta/info.json")
        if any(name not in names or zipped.getinfo(name).file_size > 4 * 1024**2 for name in required):
            raise ValueError("训练需要含平台来源记录的 LeRobot v3 导出")
        report, info = (json.loads(zipped.read(name)) for name in required)
    if (report.get("schema_version") != "local-lerobot-export.v1" or report.get("verified") is not True
            or report.get("lerobot_version") != "0.4.4" or report.get("codebase_version") != "v3.0"
            or info.get("codebase_version") != "v3.0" or report.get("action_conversion") != "none"):
        raise ValueError("训练只接受已验证且未隐式转换动作的 LeRobot 0.4.4/v3.0 导出")
    episodes = report.get("episode_provenance", [])
    if (not episodes or len(episodes) != report.get("episodes")
            or any(item.get("metadata", {}).get("split") != "TRAIN" for item in episodes)):
        raise ValueError("最小训练只接受 TRAIN 划分，不混用验证集或测试集")
    profiles = [item["metadata"]["profile"] for item in episodes]
    if (any(profile != profiles[0] for profile in profiles)
            or not all(profiles[0].get(key) for key in ("robot_id", "control_mode", "command_fields"))):
        raise ValueError("训练要求一致且完整的机器人与控制合同")
    features = report["features"]
    def numeric(key):
        value = features[key]
        shape = value.get("shape", [])
        return (value.get("dtype", "").startswith(("float", "int", "uint")) and len(shape) == 1
                and type(shape[0]) is int and 1 <= shape[0] <= 256)
    observations = sorted(key for key in features if key.startswith("observation.")
                          and not key.startswith("observation.images.") and numeric(key))
    actions = sorted(key for key in features if (key == "action" or key.startswith("action.")) and numeric(key))
    if not observations or not actions or not 0 < report.get("frames", 0) <= 100000:
        raise ValueError("训练包缺少有界数值观测、动作或有效训练帧")
    return {"report": report, "info": info, "profile": profiles[0],
            "observation_keys": observations, "action_keys": actions}


def extract(archive, destination):
    inventory(archive)
    destination = Path(destination)
    destination.mkdir()
    with ZipFile(archive) as zipped:
        for entry in zipped.infolist():
            path = destination / entry.filename
            if entry.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(entry) as source, path.open("xb") as output:
                    shutil.copyfileobj(source, output, 1024**2)
