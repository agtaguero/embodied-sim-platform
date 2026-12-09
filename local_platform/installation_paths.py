"""Portable references for editable local installations and runtime settings."""
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
NATIVE_SETTINGS_PATHS = ("binding_path", "model_python", "native_python", "native_source")
NATIVE_BINDING_PATHS = ("python", "model_root", "source_root", "checkpoint_root", "tokenizer_path")


def installation_path(value, root=PROJECT_ROOT, *, portable=False):
    """Anchor installation references at their owner, preserving venv interpreter links."""
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("Installation path is empty")
    path = Path(value)
    if ".." in path.parts:
        raise ValueError("Installation paths cannot contain '..'")
    root = Path(root).resolve()
    absolute = root / path
    if portable and absolute.is_relative_to(root):
        return str(absolute.relative_to(root))
    return str(absolute)


def installation_fields(record, fields, root=PROJECT_ROOT, *, portable=False):
    if not isinstance(record, dict):
        raise ValueError("Installation settings must be an object")
    return {key: installation_path(value, root, portable=portable) if key in fields and value else value
            for key, value in record.items()}


def runtime_settings_paths(settings, root=PROJECT_ROOT, *, portable=False):
    """Transform only user-configurable locations, never receipts, hashes or other metadata."""
    result = dict(settings)
    if "runtimes" in settings:
        runtimes = {}
        for name, entry in settings["runtimes"].items():
            if isinstance(entry, dict):
                entry = installation_fields(entry, ("python", "source_path", "source"), root, portable=portable)
            elif entry:
                entry = installation_path(entry, root, portable=portable)
            runtimes[name] = entry
        result["runtimes"] = runtimes
    for name in ("robotwin_execution", "robocasa_execution"):
        if name in settings:
            result[name] = installation_fields(settings[name], NATIVE_SETTINGS_PATHS, root, portable=portable)
    return result
