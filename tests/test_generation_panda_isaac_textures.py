"""Manifest-only Panda USD visuals; authoring checks never start an engine."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import textwrap

import pytest

from local_platform.generation.native_port_isaac_assets import texture_bindings, author


@pytest.fixture
def snapshot(tmp_path):
    files = {"panda.urdf": b'<robot><link><visual><geometry><mesh filename="visual.obj"/></geometry></visual></link></robot>',
             "panda.srdf": b"<robot/>", "visual.obj": b"v 0 0 0\n", "declared.png": b"declared texture"}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    entry = {"mesh": "visual.obj", "texture": None}
    value = {"schema_version": "maniskill-native-port-assets.v1", "task_id": "PushCube-v1", "robot_id": "panda",
             "source_version": "3.0.1", "files": {n: hashlib.sha256(v).hexdigest() for n, v in files.items()},
             "robot_visuals": [entry], "table_visuals": [dict(entry)]}
    (tmp_path / "manifest.json").write_text(json.dumps(value))
    return tmp_path


def frozen_sha(directory):
    return hashlib.sha256((directory / "manifest.json").read_bytes()).hexdigest()


def test_undeclared_matching_png_is_never_selected(snapshot):
    sha = frozen_sha(snapshot)
    assert texture_bindings(snapshot, sha) == {"visual": None}
    (snapshot / "visual.png").write_bytes(b"unmanifested PNG must never be loaded")
    assert texture_bindings(snapshot, sha) == {"visual": None}


def test_explicit_texture_can_have_a_different_stem(snapshot):
    manifest = json.loads((snapshot / "manifest.json").read_text())
    for field in ("robot_visuals", "table_visuals"):
        manifest[field][0]["texture"] = "declared.png"
    (snapshot / "manifest.json").write_text(json.dumps(manifest))
    assert texture_bindings(snapshot, frozen_sha(snapshot)) == {"visual": snapshot / "declared.png"}


@pytest.mark.parametrize("change", ["modify", "delete", "manifest"])
def test_author_freshly_rejects_changed_frozen_assets_before_usd_import(snapshot, change):
    sha = frozen_sha(snapshot)
    texture_bindings(snapshot, sha)
    if change == "modify":
        (snapshot / "declared.png").write_bytes(b"changed texture!")
    elif change == "delete":
        (snapshot / "declared.png").unlink()
    else:
        (snapshot / "manifest.json").write_text((snapshot / "manifest.json").read_text() + " ")
    with pytest.raises(ValueError, match="differs"):
        author(None, None, snapshot, sha)


def test_material_stem_collisions_cannot_select_a_conflicting_texture(snapshot):
    manifest = json.loads((snapshot / "manifest.json").read_text())
    manifest["table_visuals"][0]["texture"] = "declared.png"
    (snapshot / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="conflicting"):
        texture_bindings(snapshot, frozen_sha(snapshot))


def test_real_usd_authorship_ignores_extra_pngs_without_simulation(tmp_path):
    root = Path(__file__).resolve().parents[1]
    runtime = root / ".runtimes/envs/isaaclab"
    installed = root / ".runtimes/assets/generation-native-ports/maniskill-panda-push-v1"
    if not runtime.exists() or not installed.exists():
        pytest.skip("Pinned Isaac USD libraries and original Panda snapshot are not installed")
    snapshot = tmp_path / "snapshot"
    shutil.copytree(installed, snapshot)
    manifest = json.loads((snapshot / "manifest.json").read_text())
    extras = []
    for entry in manifest["robot_visuals"] + manifest["table_visuals"]:
        if entry["texture"] is None:
            name = Path(entry["mesh"]).stem + ".png"
            (snapshot / name).write_bytes(b"this unmanifested image must not become a USD texture")
            extras.append(name)
    assert len(extras) == 27
    cache = runtime / "lib/python3.12/site-packages/isaacsim/extscache"
    usd, schema = next(cache.glob("omni.usd.libs-*")), next(cache.glob("omni.usd.schema.physx-*"))
    python = runtime / "bin/python"
    base = subprocess.check_output([str(python), "-c", "import sys;print(sys.base_prefix)"], text=True).strip()
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (usd, schema, root))),
               LD_LIBRARY_PATH=os.pathsep.join(map(str, (Path(base) / "lib", usd / "bin", schema / "bin"))),
               OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    code = textwrap.dedent('''
        import json, sys
        from pathlib import Path
        from pxr import Plug
        Plug.Registry().RegisterPlugins(sys.argv[2] + '/plugins/*/resources/plugInfo.json')
        from pxr import Usd
        from local_platform.generation.native_ports.assets import read_manifest
        from local_platform.generation.native_ports.mujoco_engine import MujocoEngine
        from local_platform.generation.native_ports.task import scene
        from local_platform.generation.native_port_isaac_assets import author
        directory = Path(sys.argv[1]); manifest, sha = read_manifest(directory)
        kin = MujocoEngine(directory, scene(42), sha, rgb=False)
        kin.step = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('No physics'))
        stage = Usd.Stage.CreateInMemory()
        author(stage, kin, directory, sha)
        actual = {prim.GetAttribute('inputs:file').Get().path for prim in stage.Traverse()
                  if prim.GetAttribute('info:id').Get() == 'UsdUVTexture'}
        expected = {str(directory / entry['texture']) for field in ('robot_visuals', 'table_visuals')
                    for entry in manifest[field] if entry['texture'] is not None}
        assert actual == expected == {str(directory / 'table_3.png')}, (actual, expected)
        assert kin.steps == 0 and kin.data.time == 0
        kin.close()
        print(json.dumps({'texture_count': len(actual), 'unmanifested_pngs_ignored': 27, 'physics_steps': 0}))
    ''')
    result = subprocess.run([str(python), "-c", code, str(snapshot), str(schema)], env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"unmanifested_pngs_ignored": 27' in result.stdout
