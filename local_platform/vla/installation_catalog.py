"""Read-only installation display; kept outside frozen validation identities."""
from . import control as lifecycle
from .artifacts import IncompleteInstallationError


def catalog(pretrained):
    registered = pretrained.models.list()
    items = []
    cluster = getattr(getattr(pretrained, "compute_lock", None), "cluster_execution", None)
    for key, definition in lifecycle.MODELS.items():
        row = {k: definition[k] for k in ("name", "repository", "access_note")}
        row.update(key=key, status="NOT_INSTALLED", installed_bytes=0, model_id=None, error=None,
                   installation_status="NOT_INSTALLED", installation_error=None,
                   validation_stage=None, validation_created_at=None, validated_installation_matches=None)
        if cluster is not None and cluster.executor.configuration.artifact_backend == "s3":
            row.update(cluster.model_qualifications.pretrained_inputs(key, definition["checkpoint"], registered))
            items.append(row)
            continue
        folder = lifecycle.paths(key)["checkpoint_dir"]
        installation_identity = weights = None
        if (folder / "installation.json").is_file():
            try:
                installation, weights = lifecycle.validate_installation(folder, key)
                installation_identity = lifecycle.digest(installation)
                row.update(status="INSTALLED", installation_status="INSTALLED",
                           installed_bytes=sum(f["size_bytes"] for f in installation["files"]))
            except IncompleteInstallationError as exc:
                row.update(status="NOT_INSTALLED", error=str(exc), installation_error=str(exc))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                row.update(status="REJECTED", installation_status="INVALID",
                           error=str(exc), installation_error=str(exc))
        elif folder.is_dir():
            # For partial downloads, count only visible artifacts.
            for path in folder.rglob("*"):
                try:
                    if path.is_file() and not path.is_symlink() and not any(x.startswith(".") for x in path.relative_to(folder).parts):
                        row["installed_bytes"] += path.stat().st_size
                except FileNotFoundError:
                    pass  # Atomic download promotion can race with a read-only status poll.
        candidates = [m for m in registered if m.get("algorithm") == key and lifecycle.owns_model(m)]
        current = next((m for m in candidates if installation_identity and m.get("status") == "READY"
                        and m.get("installation_sha256") == installation_identity and m.get("weights_sha256") == weights), None)
        if current:
            row["ready_model_id"] = current["id"]
        pending = next((m for m in candidates if m.get("status") == "VALIDATING"), None)
        model = pending or current or next(iter(candidates), None)
        if model:
            row.update(model_id=model["id"], qualified_status=model.get("qualified_status", model["status"]),
                       validation_stage=model.get("validation_stage"),
                       validation_created_at=model.get("created_at"))
            if installation_identity is not None:
                # The model view checks current admission; the installation can
                # still match the historical weights when its runtime has changed.
                matches = (model.get("installation_sha256") == installation_identity
                           and model.get("weights_sha256") == weights)
                row["validated_installation_matches"] = matches
                if matches:
                    row.update(status=model["status"], error=model.get("error"))
                elif model["status"] == "VALIDATING":
                    row.update(status="VALIDATING", error="当前安装与正在验证的冻结身份不同；请停止旧验证后重新验证")
                else:
                    row.update(status="INSTALLED", error="当前安装与最近一次验证身份不一致，请重新验证")
            elif model["status"] == "VALIDATING":
                row.update(status="VALIDATING", error=row["installation_error"]
                           or "当前安装不完整；正在进行的验证不代表当前安装可用")
            elif row["qualified_status"] == "READY":
                row.update(status="REJECTED", error=row["error"] or "已验证模型文件缺失，请恢复完整安装后重新验证")
        items.append(row)
    return items
