"""Roll a registered, single-service Docker Compose project by immutable image."""

from contextlib import contextmanager, nullcontext
import errno
import logging
import fcntl
from hashlib import sha256
import json
import os
import pwd
from pathlib import Path
import re
import stat
import subprocess
import tempfile

if __package__:
    from . import release_inventory
else:
    import release_inventory


_IMAGE = re.compile(r"[a-z0-9][a-z0-9.:/_-]*@sha256:[0-9a-f]{64}\Z")
_VARIABLE = "SIM_PLATFORM_RELEASE_IMAGE"


def validate(target):
    file = Path(target["file"])
    wait = target.get("waitSeconds", 600)
    if (type(wait) is not int or wait < 1 or not file.is_absolute() or not re.fullmatch(r"[a-f0-9]{64}", target["fileSha256"])
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", target["project"])
            or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", target["service"])):
        raise ValueError("Invalid registered Compose service")
    return "/".join(("docker", target["project"], target["service"]))


def local_image(site, image):
    formal = site["formal"]["pull"] + "/sim-platform/"
    if image.startswith(formal):
        authority = site["formal"].get("dockerPull", site["formal"]["pull"])
        return authority + "/sim-platform/" + image.removeprefix(formal)
    return image


def declared_image(site, image):
    registry = site["formal"]
    local = registry.get("dockerPull", registry["pull"]) + "/sim-platform/"
    if image.startswith(local):
        return registry["pull"] + "/sim-platform/" + image.removeprefix(local)
    return image


def _files(target):
    file = Path(target["file"])
    if file.resolve(strict=True) != file or sha256(file.read_bytes()).hexdigest() != target["fileSha256"]:
        raise ValueError("Registered Compose definition changed")
    env = file.with_name(".env")
    if env.resolve(strict=True) != env:
        raise ValueError("Invalid Compose image environment file")
    raw = env.read_text()
    prefix = _VARIABLE + "="
    if not raw.startswith(prefix) or not raw.endswith("\n") or not _IMAGE.fullmatch(raw[len(prefix):-1]):
        raise ValueError("Compose .env must contain its single immutable release image")
    return file, env, raw[len(prefix):-1]


def _compose(target, image, args):
    file, env, _ = _files(target)
    if not _IMAGE.fullmatch(image):
        raise ValueError("Compose service requires an immutable image")
    return subprocess.check_output(
        ["docker", "compose", "--env-file", str(env), "--project-name", target["project"],
         "--file", str(file), *args], env={**os.environ, _VARIABLE: image}, text=True).strip()


def _service(target, image):
    config = json.loads(_compose(target, image, ["config", "--format", "json"]))
    services = config.get("services", {})
    name = target["service"]
    if set(services) != {name}:
        raise ValueError("A registered Compose definition must own exactly one service")
    row = services[name]
    if (row.get("image") != image or row.get("container_name") != target["name"] or "build" in row
            or row.get("depends_on")):
        raise ValueError("Compose service differs from its enrolled image or container")
    return _compose(target, image, ["config", "--hash", name]).split()[-1]


def _container(target):
    name = target["name"]
    ids = subprocess.check_output(["docker", "container", "ls", "--all", "--no-trunc", "--filter",
                                   "name=^/" + re.escape(name) + "$", "--format", "{{.ID}}"], text=True).split()
    if not ids:
        return None
    if len(ids) != 1:
        raise ValueError("Ambiguous enrolled Docker service")
    fmt = '[{{json .Name}},{{json .Config.Image}},{{json .Image}},{{json .Config.Labels}},{{json .State.Running}},{{json .State.Health}}]'
    raw = subprocess.check_output(["docker", "inspect", "--type", "container", "--format", fmt, ids[0]], text=True)
    actual, image, image_id, labels, running, health = json.loads(raw)
    if (actual != "/" + name or labels.get("com.docker.compose.project") != target["project"]
            or labels.get("com.docker.compose.service") != target["service"]):
        raise ValueError(f"Docker container belongs to a different owner: {name}")
    return dict(id=ids[0], image=image, image_id=image_id, recipe=labels.get("com.docker.compose.config-hash"),
                ready=running and (health is None or health["Status"] == "healthy"))


def current(site, target, *, expected=None, ids=None):
    _, _, saved = _files(target)
    row = _container(target)
    if (not row or not row["ready"] or row["image"] != saved or _service(target, saved) != row["recipe"]
            or (expected is not None and local_image(site, expected) != saved)):
        raise ValueError(f"Compose service did not read back the enrolled release: {target['name']}")
    local = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", saved], text=True).strip()
    if local != row["image_id"] or (ids is not None and local not in ids):
        raise ValueError("Docker container is running a different image")
    return declared_image(site, saved), row["id"]


@contextmanager
def service_lock(target):
    file, _, _ = _files(target)
    descriptor = os.open(file.with_name(".release-compose.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


@contextmanager
def _prepared_env(env, image):
    metadata = env.stat()
    with tempfile.NamedTemporaryFile(mode="w", dir=env.parent, prefix=".release-compose-env-", delete=False) as out:
        replacement = Path(out.name)
        try:
            out.write(_VARIABLE + "=" + image + "\n")
            out.flush()
            created = os.fstat(out.fileno())
            mode = stat.S_IMODE(metadata.st_mode)
            if created.st_gid != metadata.st_gid:
                try:
                    os.fchown(out.fileno(), -1, metadata.st_gid)
                except PermissionError as error:
                    group_access, other_access = (mode >> 3) & 7, mode & 7
                    if error.errno != errno.EPERM or group_access != other_access:
                        raise
                    logging.getLogger(__name__).warning("Preserving equivalent group access for %s", env)
            if created.st_uid != metadata.st_uid:
                try:
                    os.fchown(out.fileno(), metadata.st_uid, -1)
                except PermissionError as error:
                    # The original owner must retain at least the same read access.
                    if error.errno != errno.EPERM:
                        raise
                    owner = pwd.getpwuid(metadata.st_uid)
                    groups = os.getgrouplist(owner.pw_name, owner.pw_gid)
                    readable = mode & (0o040 if os.fstat(out.fileno()).st_gid in groups else 0o004)
                    if mode & 0o400 and not readable:
                        raise
                    logging.getLogger(__name__).warning("Could not preserve ownership of %s", env)
            os.fchmod(out.fileno(), mode)
            os.fsync(out.fileno())
            yield replacement
        finally:
            replacement.unlink(missing_ok=True)


def _roll(site, target, before, after):
    file, env, saved = _files(target)
    old, new = local_image(site, before), local_image(site, after)
    if saved not in {old, new}:
        raise ValueError("Concurrent change to the registered Compose image")
    recipe = _service(target, new)
    row = _container(target)
    if row and (row["image"] not in {old, new} or row["recipe"] != _service(target, row["image"])):
        raise ValueError("Concurrent change to the enrolled Docker container")
    with _prepared_env(env, new) if saved != new else nullcontext() as replacement:
        if not row or row["image"] != new or row["recipe"] != recipe or not row["ready"]:
            _compose(target, new, ["up", "--detach", "--no-deps", "--no-build", "--wait",
                                   "--wait-timeout", str(target.get("waitSeconds", 600)), target["service"]])
        if replacement:
            if _files(target)[2] != saved:
                raise ValueError("Compose recovery input changed during rollout")
            os.replace(replacement, env)
            directory = os.open(file.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    return current(site, target, expected=after)


def apply(site, target, before, after):
    with service_lock(target):
        return _roll(site, target, before, after)


def start(site, target):
    """Start the last recorded image, including on a host with no container."""
    with service_lock(target):
        saved = _files(target)[2]
        return _roll(site, target, saved, saved)


def watch(site, target, receipt, *, verify=None):
    """Bind this supervisor invocation to the specific container it started."""
    with service_lock(target):
        saved = _files(target)[2]
        _, cid = _roll(site, target, saved, saved)
        if verify is not None:
            verify(cid)
        release_inventory.write(receipt, {"consumer": validate(target), "id": cid,
                                          "invocation": os.environ.get("INVOCATION_ID")})
    subprocess.run(["docker", "wait", cid], check=True, stdout=subprocess.DEVNULL)
    # The systemd restart policy also covers a clean exit of a persistent store.
    return 1


def stop_watched(target, receipt):
    """Stop only the container bound to this invocation, even across a rollout."""
    with service_lock(target):
        if not receipt.exists():
            return
        record = release_inventory.read(receipt)
        if record["consumer"] != validate(target):
            raise ValueError("Supervisor receipt belongs to another Compose service")
        if record["invocation"] != os.environ.get("INVOCATION_ID"):
            return
        row = _container(target)
        if row and row["id"] == record["id"]:
            subprocess.run(["docker", "stop", "--time", "35", row["id"]], check=True, stdout=subprocess.DEVNULL)
        receipt.unlink()
