"""Provider-declared identity reads for the generation catalog.

A provider registration's ``catalog`` names the functions that bind its
official sources, assets and runtime inputs into a recipe's execution
conditions. The catalog runs them in order; it holds no provider list.

Each group stops at its first failure, which becomes the recipe's unavailable
reason (prefixed by the group's ``error``); a later failing group replaces an
earlier reason. ``shared`` reads are reused, failures included, only within one
catalog request and for the same arguments and runtime binding. Functions resolve only inside ``local_platform.generation`` and
``local_platform.runners`` modules named by the reviewed registration.
"""
from __future__ import annotations

from copy import deepcopy
import importlib
import json
import re
import subprocess

READ = re.compile(r"(generation|runners)(\.[a-z_][a-z0-9_]*)+:[a-z_][a-z0-9_]*\Z")
TOKEN = re.compile(r"(runtime_root|(recipe|execution)(\.[a-z_][a-z0-9_]*)+|callable:(generation|runners)(\.[a-z_][a-z0-9_]*)+:[a-z_][a-z0-9_]*)\Z")
FIELD = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
ERRORS = (ValueError, OSError, KeyError, TypeError, AttributeError, RuntimeError, subprocess.SubprocessError)


def _reference(value):
    if not isinstance(value, str) or READ.fullmatch(value) is None:
        raise ValueError("Catalog reads must name a generation or runners function")
    return value


def _call(step):
    if set(step) - {"field", "read", "arguments", "fresh", "shared", "merge", "requires_runtime"}:
        raise ValueError("Unknown catalog read field")
    _reference(step.get("read"))
    arguments = step.get("arguments", [])
    if not isinstance(arguments, list) or any(not isinstance(a, str) or TOKEN.fullmatch(a) is None for a in arguments):
        raise ValueError("Catalog read arguments must be declared tokens")
    if any(key in step and type(step[key]) is not bool for key in ("fresh", "shared", "merge", "requires_runtime")):
        raise ValueError("Catalog read flags must be booleans")
    if bool(step.get("merge")) == ("field" in step):
        raise ValueError("A catalog read either sets one field or merges its result")
    if "field" in step and (not isinstance(step["field"], str) or FIELD.fullmatch(step["field"]) is None):
        raise ValueError("Catalog read field must be a short identifier")


def validate(value):
    """Check a registration's ``catalog`` declaration; raises ValueError."""
    if not isinstance(value, dict) or set(value) - {"groups", "robots", "evidence"}:
        raise ValueError("Invalid provider catalog declaration")
    if value.get("evidence", "official_mimicgen") != "official_mimicgen":
        raise ValueError("Unknown catalog evidence profile")
    if "robots" in value:
        robots = value["robots"]
        if not isinstance(robots, dict) or set(robots) - {"read", "arguments"}:
            raise ValueError("Invalid catalog robot read")
        _call({**robots, "merge": True})
    groups = value.get("groups", [])
    if not isinstance(groups, list) or len(groups) > 8:
        raise ValueError("Catalog groups must be a bounded list")
    for group in groups:
        if (not isinstance(group, dict) or set(group) - {"steps", "error", "requires_runtime"}
                or not isinstance(group.get("error", ""), str) or type(group.get("requires_runtime", False)) is not bool
                or not isinstance(group.get("steps"), list) or not 1 <= len(group["steps"]) <= 8):
            raise ValueError("Invalid catalog group")
        for step in group["steps"]:
            if not isinstance(step, dict):
                raise ValueError("Invalid catalog step")
            if "require_versions" in step:
                versions = step["require_versions"]
                if (set(step) != {"require_versions", "message"} or not isinstance(step["message"], str)
                        or not isinstance(versions, list) or not versions or any(not isinstance(v, str) for v in versions)):
                    raise ValueError("Invalid catalog version requirement")
            else:
                _call(step)
    return value


def _function(reference):
    module, _, name = _reference(reference).partition(":")
    return getattr(importlib.import_module("local_platform." + module), name)


class CatalogReads:
    """One catalog request's provider reads and their shared results."""

    def __init__(self, runtime_root):
        self.runtime_root = runtime_root
        self.shared = {}

    def _argument(self, token, recipe, execution):
        if token == "runtime_root":
            return self.runtime_root
        if token.startswith("callable:"):
            return _function(token[len("callable:"):])
        scope, *path = token.split(".")
        value = recipe if scope == "recipe" else execution
        for key in path:
            value = value[key]
        return value

    def _read(self, step, recipe, execution, binding=None):
        arguments = [self._argument(token, recipe, execution) for token in step.get("arguments", [])]
        options = {"fresh": True} if step.get("fresh") else {}
        if not step.get("shared"):
            return _function(step["read"])(*arguments, **options)
        key = json.dumps([step["read"], [str(a) for a in arguments], options, binding], sort_keys=True, default=str)
        if key not in self.shared:
            try:
                self.shared[key] = (_function(step["read"])(*arguments, **options), None)
            except ERRORS as exc:
                self.shared[key] = (None, exc)
        value, error = self.shared[key]
        if error is not None:
            raise error
        return deepcopy(value)

    def apply(self, declaration, recipe, execution, runtime_binding):
        """Add declared identities to ``execution``; return the unavailable reason or ''."""
        runtime_available = runtime_binding["available"]
        reason = ""
        for group in (declaration or {}).get("groups", []):
            if group.get("requires_runtime") and not runtime_available:
                continue
            try:
                for step in group["steps"]:
                    if step.get("requires_runtime") and not runtime_available:
                        continue
                    if "require_versions" in step:
                        if not all(execution.get("versions", {}).get(name) for name in step["require_versions"]):
                            raise ValueError(step["message"])
                    elif step.get("merge"):
                        execution.update(self._read(step, recipe, execution, runtime_binding))
                    else:
                        execution[step["field"]] = self._read(step, recipe, execution, runtime_binding)
            except ERRORS as exc:
                detail = str(exc)
                if detail == "Official source and HDF5 have different registered installation roots":
                    # This provider error also covers an in-place source change.
                    # Only the identity mismatch is common to both failures.
                    detail = ("官方源身份与准备记录不一致，请核对源示范和资产。"
                              "若已迁移，请确认官方源与 HDF5 来自同一登记目录。")
                reason = group.get("error", "") + detail
        return reason

    def robots(self, declaration, recipe, execution):
        """Robots whose assets the recipe needs; a declared read replaces ``recipe.robot_id``."""
        read = (declaration or {}).get("robots")
        if read is not None:
            return self._read(read, recipe, execution)
        return recipe["robot_id"] if isinstance(recipe["robot_id"], list) else [recipe["robot_id"]]
