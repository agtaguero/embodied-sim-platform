"""Freeze robot configs derived by RoboDojo's asset-path initialization rule.

The pinned utils/update_embodiment_config_path.py replaces ASSETS_PATH in
Assets/Robots/**/*_tmp.yml and writes the corresponding .yml. We apply that
same substitution only to verified inventory entries. Original templates stay
unchanged; an existing conflicting config is never overwritten automatically.
"""
import hashlib
from pathlib import Path

from local_platform.native.artifacts import safe_target
from .contracts import regular_bytes


def render_configuration(template, root):
    return template.decode().replace("${ASSETS_PATH}", str(root)).replace("$ASSETS_PATH", str(root)).encode()


def robot_configurations(root, files, *, initialize=False):
    root = Path(root).resolve(strict=True)
    templates = [item for item in files if item["path"].startswith("Assets/Robots/")
                 and item["path"].endswith("_tmp.yml")]
    if not any(item["path"] == "Assets/Robots/x5/curobo_tmp.yml" for item in templates):
        raise ValueError("Verified inventory lacks the native x5 planner template")
    result = {}
    for item in templates:
        template = regular_bytes(safe_target(root, item["path"]))
        if hashlib.sha256(template).hexdigest() != item["sha256"]:
            raise ValueError(f"Robot configuration template changed: {item['path']}")
        expected = render_configuration(template, root)
        relative = item["path"].removesuffix("_tmp.yml") + ".yml"
        target = safe_target(root, relative)
        if initialize and not target.exists():
            with target.open("xb") as stream:
                stream.write(expected)
        if not target.is_file():
            raise ValueError(f"Native robot configuration is missing; run asset setup --initialize-native: {relative}")
        if regular_bytes(target) != expected:
            raise ValueError(f"Native robot configuration differs from its verified template: {relative}")
        result[relative] = hashlib.sha256(expected).hexdigest()
    return result
