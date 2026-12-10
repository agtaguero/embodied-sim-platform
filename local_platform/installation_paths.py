"""Portable references for editable local installations and runtime settings."""
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
NATIVE_SETTINGS_PATHS = ("binding_path", "model_python", "native_python", "native_source")
NATIVE_BINDING_PATHS = ("python", "model_root", "source_root", "checkpoint_root", "tokenizer_path")


def installation_path(value, root=PROJECT_ROOT, *, portable=False, legacy_absolute=False):
    """Anchor installation references at their owner, preserving venv interpreter links."""
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("Installation path is empty")
    path = Path(value)
    if ".." in path.parts:
        if not legacy_absolute or not path.is_absolute():
            raise ValueError("Installation paths cannot contain '..'")
        # Older settings saved absolute paths verbatim. Resolve through the last
        # parent component, leaving the trailing venv interpreter link intact.
        parts = path.parts
        split = len(parts) - parts[::-1].index("..")
        path = Path(*parts[:split]).resolve().joinpath(*parts[split:])
    root = Path(root).resolve()
    absolute = root / path
    if portable and absolute.is_relative_to(root):
        return str(absolute.relative_to(root))
    return str(absolute)


def installation_fields(record, fields, root=PROJECT_ROOT, *, portable=False, legacy_absolute=False):
    if not isinstance(record, dict):
        raise ValueError("Installation settings must be an object")
    return {key: installation_path(value, root, portable=portable, legacy_absolute=legacy_absolute) if key in fields and value else value
            for key, value in record.items()}


def runtime_settings_paths(settings, root=PROJECT_ROOT, *, portable=False):
    """Transform only user-configurable locations, never receipts, hashes or other metadata."""
    result = dict(settings)
    options = dict(portable=portable, legacy_absolute=not portable)
    if "runtimes" in settings:
        runtimes = {}
        for name, entry in settings["runtimes"].items():
            if isinstance(entry, dict):
                entry = installation_fields(entry, ("python", "source_path", "source"), root, **options)
            elif entry:
                entry = installation_path(entry, root, **options)
            runtimes[name] = entry
        result["runtimes"] = runtimes
    for name in ("robotwin_execution", "robocasa_execution"):
        if name in settings:
            result[name] = installation_fields(settings[name], NATIVE_SETTINGS_PATHS, root, **options)
    return result
