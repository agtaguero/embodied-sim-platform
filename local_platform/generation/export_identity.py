"""Identity of the official LeRobot export entry, independent of generation workers."""
import hashlib
import json
from pathlib import Path

from local_platform.native.source_identity import with_execution_dependencies

ROOT = Path(__file__).resolve().parents[2]


def code_sources(root=None):
    return with_execution_dependencies(ROOT if root is None else root,
                                       ["local_platform/generation/lerobot_export.py"])


def code_identity(root=None):
    root = Path(ROOT if root is None else root).resolve()
    sources = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in code_sources(root)}
    return hashlib.sha256(json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_code_identity(expected):
    if code_identity() != expected:
        raise ValueError("LeRobot 导出代码身份已改变，请重新冻结并验证")
