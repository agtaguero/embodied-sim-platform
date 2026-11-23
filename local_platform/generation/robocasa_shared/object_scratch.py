"""Give the official object loader a private directory for its postprocessed XML."""
from contextlib import contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from local_platform.robocasa_assets import TREES


def object_factory(original, object_root, scratch):
    class ScratchObject(original):
        def __init__(self, *, name, mjcf_path, **kwargs):
            model = Path(mjcf_path)
            if (not model.is_absolute() or model.resolve(strict=True) != model or not model.is_relative_to(object_root)
                    or model.suffix != ".xml" or not model.is_file()):
                raise ValueError("Native object must use its verified ordinary MJCF file")
            self._registered_folder = str(model.parent)
            # RoboCasa creates and removes a transformed sibling XML while its
            # constructor runs. Keep the selected source byte-identical.
            with TemporaryDirectory(dir=scratch, prefix="mjcf-") as directory:
                selected = Path(directory) / model.name
                selected.symlink_to(model)
                super().__init__(name=name, mjcf_path=str(selected), **kwargs)
            self.mjcf_path = str(model)

        def resolve_asset_dependency(self):
            # robosuite resolves meshes and textures relative to self.folder.
            # Retain the official directory in the live model and saved scene.
            self.folder = self._registered_folder
            super().resolve_asset_dependency()

    return ScratchObject


@contextmanager
def native_object_scratch(runtime_root, task_id):
    layout = os.environ.get("SIM_PLATFORM_FROZEN_SOURCE_LAYOUT")
    if layout is None:
        yield
        return
    if layout != "robocasa-mimicgen/" + task_id:
        raise ValueError("Native object scratch requires this task's frozen source layout")
    object_root = Path(runtime_root) / TREES["robocasa"] / "objects"
    if (not object_root.is_dir() or object_root.resolve(strict=True) != object_root
            or not os.statvfs(object_root).f_flag & os.ST_RDONLY):
        raise ValueError("Registered native objects require a read-only mount")
    from robocasa.models.objects.objects import MJCFObject
    from robocasa.utils import env_utils

    if env_utils.MJCFObject is not MJCFObject:
        raise ValueError("RoboCasa object constructor differs from its registered runtime")
    with TemporaryDirectory(prefix="robocasa-objects-") as scratch:
        env_utils.MJCFObject = object_factory(MJCFObject, object_root, scratch)
        try:
            yield
        finally:
            env_utils.MJCFObject = MJCFObject
