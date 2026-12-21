#!/usr/bin/env python3
"""Recompute native RoboCasa predicates from saved initial and final states.

The formulae follow the fixed RoboCasa kitchen_pick_place.py / kitchen_drawer.py,
object_utils.py, objects.py, and cabinets.py sources bound by each dataset.
This restores states for inspection. It does not replay actions or verify that
the recorded final state was reached by those actions.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import copy
import hashlib
import importlib.metadata
import json
import os
import platform
from pathlib import Path
import sys
import time

TASKS = {
    'PickPlaceCounterToSink',
    'PickPlaceCabinetToCounter', 'PickPlaceStoveToCounter', 'PickPlaceCounterToStove',
    'PickPlaceCounterToCabinet', 'PickPlaceCounterToDrawer', 'PickPlaceDrawerToCounter',
    'PickPlaceCounterToMicrowave', 'PickPlaceMicrowaveToCounter', 'PickPlaceSinkToCounter',
    'OpenDrawer', 'CloseDrawer',
}
DRAWER_TASKS = {'PickPlaceCounterToDrawer', 'PickPlaceDrawerToCounter', 'OpenDrawer', 'CloseDrawer'}


def contact_pairs(env, first, second):
    """Match both geom orders in current ncon, including margin contacts."""
    first_ids = {env.sim.model.geom_name2id(name) for name in first.contact_geoms}
    second_ids = {env.sim.model.geom_name2id(name) for name in second.contact_geoms}
    pairs = []
    for index in range(env.sim.data.ncon):
        contact = env.sim.data.contact[index]
        a, b = int(contact.geom1), int(contact.geom2)
        if (a in first_ids and b in second_ids) or (b in first_ids and a in second_ids):
            pairs.append([a, b])
    return pairs


def bbox(obj):
    import numpy as np
    elem = obj._regions['bbox']['elem']
    center = np.fromstring(elem.get('pos'), sep=' ')
    halfsize = np.fromstring(elem.get('size'), sep=' ')
    if (center.shape != (3,) or halfsize.shape != (3,)
            or not np.all(np.isfinite(center)) or not np.all(np.isfinite(halfsize))
            or np.any(halfsize <= 0)):
        raise ValueError('Invalid object bounding box')
    return center, halfsize


def yaw_matrix(yaw):
    import numpy as np
    c, s = np.cos(yaw), np.sin(yaw)
    return np.array([[c, -s, 0.], [s, c, 0.], [0., 0., 1.]])


def object_corners(env):
    import itertools
    import numpy as np
    center, halfsize = bbox(env.objects['obj'])
    body = env.obj_body_id['obj']
    # Fixed robosuite quat2mat uses float32 intermediates. Preserve that
    # precision at strict projection boundaries, without calling the helper.
    import math
    quat = np.asarray(env.sim.data.body_xquat[body]).astype(np.float32).copy()
    if quat.shape != (4,) or not np.all(np.isfinite(quat)):
        raise ValueError('Invalid saved object quaternion')
    norm_squared = float(np.dot(quat, quat))
    if norm_squared < np.finfo(float).eps*4:
        rotation = np.eye(3)
    else:
        quat *= math.sqrt(2.0/norm_squared)  # MuJoCo wxyz, float32 in-place result.
        products = np.outer(quat, quat)
        rotation = np.array([
            [1.-products[2, 2]-products[3, 3], products[1, 2]-products[3, 0], products[1, 3]+products[2, 0]],
            [products[1, 2]+products[3, 0], 1.-products[1, 1]-products[3, 3], products[2, 3]-products[1, 0]],
            [products[1, 3]-products[2, 0], products[2, 3]+products[1, 0], 1.-products[1, 1]-products[2, 2]],
        ])
    return np.array([env.sim.data.body_xpos[body] + rotation @ (center+halfsize*sign)
                     for sign in itertools.product((-1, 1), repeat=3)])


def inside_fixture(env, fixture, *, drawer=False, sink=False):
    """Recompute OU.obj_inside_of projection inequalities.

    The 0.05 tolerance is added to unnormalised dot products, not metres.
    Drawer geometry comes from the CURRENT reg_int geom, not cached region p0.
    Cabinet level names and the drawer int region match the fixed native classes.
    The existing CounterToSink task uses its distinct center-only, zero-tolerance
    partial_check mode over the three native basin region names.
    """
    import numpy as np
    corners = (np.array([env.sim.data.body_xpos[env.obj_body_id['obj']]])
               if sink else object_corners(env))
    tolerance = 0.0 if sink else .05
    rotation = yaw_matrix(fixture.rot)
    names = (['basin', 'basin_right', 'basin_left'] if sink else
             ['int'] if drawer else [f'level{i}' for i in range(fixture.num_levels)])
    rows = []
    for name in names:
        region = fixture._regions.get(name)
        if region is None:
            continue  # Native get_int_sites also skips absent selected regions.
        if drawer:
            halfsize = np.fromstring(region['elem'].get('size'), sep=' ')
            if halfsize.shape != (3,) or not np.all(np.isfinite(halfsize)) or np.any(halfsize <= 0):
                raise ValueError('Invalid drawer interior bounding box')
            center_world = np.asarray(env.sim.data.get_geom_xpos(f'{fixture.naming_prefix}reg_int'))
            # Match update_state's inverse fixture transform followed by get_int_sites.
            center = np.linalg.inv(rotation) @ (center_world-np.asarray(fixture.pos))
            points = [center + halfsize*sign for sign in
                      [(-1, -1, -1), (1, -1, -1), (-1, 1, -1), (-1, -1, 1)]]
        else:
            points = [np.asarray(region[key]) for key in ('p0', 'px', 'py', 'pz')]
        p0, px, py, pz = [np.asarray(fixture.pos)+rotation@point for point in points]
        margins = []
        for axis, end in ((px-p0, px), (py-p0, py), (pz-p0, pz)):
            values = np.array([np.dot(axis, point) for point in corners])
            margins.append([float(np.min(values-(np.dot(axis, p0)-tolerance))),
                            float(np.min(np.dot(axis, end)+tolerance-values))])
        inside = all(lower >= 0 and upper >= 0 for lower, upper in margins)
        rows.append(dict(name=name, world_points=np.array([p0, px, py, pz]).tolist(),
                         projection_margins=margins, inside=inside))
    return dict(inside=any(row['inside'] for row in rows), regions=rows,
                object_bbox_world_corners=corners.tolist(), projection_tolerance=tolerance,
                partial_center_check=sink)


def all_counter_contacts(env):
    # Type membership is native metadata, not a native predicate helper. Include
    # subclasses and every scene instance, not only the selected counter ref.
    from robocasa.models.fixtures import Counter
    return [dict(name=fixture.name, type=type(fixture).__name__,
                 contact_pairs=contact_pairs(env, env.objects['obj'], fixture))
            for fixture in env.fixtures.values() if isinstance(fixture, Counter)]


def independent_predicate(env, task):
    """Use saved geometry/joints and explicit formulae, without native helpers."""
    import numpy as np
    if task not in TASKS:
        raise ValueError('Unsupported saved-state predicate')
    if task in {'OpenDrawer', 'CloseDrawer'}:
        drawer = env.drawer
        joint = f'{drawer.name}_slidejoint'
        qpos = float(env.sim.data.qpos[env.sim.model.get_joint_qpos_addr(joint)])
        depth = float(drawer.size[1])
        if not np.isfinite(qpos) or not np.isfinite(depth) or depth <= 0:
            raise ValueError('Invalid drawer joint state or depth')
        fraction = -qpos/(depth*.55)  # Native normalisation, deliberately unclamped.
        success = fraction >= .95 if task == 'OpenDrawer' else fraction <= .05
        return dict(success=success, drawer_joint=joint, drawer_qpos=qpos,
                    drawer_depth=depth, drawer_open_fraction=fraction,
                    drawer_threshold=.95 if task == 'OpenDrawer' else .05)

    obj = env.objects['obj']
    position = env.sim.data.body_xpos[env.obj_body_id['obj']]
    gripper = env.sim.data.site_xpos[env.robots[0].eef_site_id['right']]
    distance = float(np.linalg.norm(gripper-position))
    result = dict(gripper_object_distance_m=distance)
    if task == 'PickPlaceCounterToSink':
        result['fixture_geometry'] = inside_fixture(env, env.sink, sink=True)
        success = result['fixture_geometry']['inside']
    elif task in {'PickPlaceCounterToCabinet', 'PickPlaceCounterToDrawer'}:
        is_drawer = task == 'PickPlaceCounterToDrawer'
        result['fixture_geometry'] = inside_fixture(env, env.drawer if is_drawer else env.cab,
                                                    drawer=is_drawer)
        success = result['fixture_geometry']['inside']
        if is_drawer:
            result['counter_contacts'] = all_counter_contacts(env)
            success = success and not any(row['contact_pairs'] for row in result['counter_contacts'])
    elif task == 'PickPlaceDrawerToCounter':
        result['counter_contacts'] = all_counter_contacts(env)
        success = any(row['contact_pairs'] for row in result['counter_contacts'])
    else:
        target = env.counter if task == 'PickPlaceCabinetToCounter' else env.objects['container']
        pairs = contact_pairs(env, obj, target)
        result.update(object_target_contact_pairs=pairs, object_container_xy_distance_m=None)
        success = bool(pairs)
        if task == 'PickPlaceCounterToMicrowave':
            result['container_fixture_contact_pairs'] = contact_pairs(env, target, env.microwave)
            success = success and bool(result['container_fixture_contact_pairs'])
        elif task != 'PickPlaceCabinetToCounter':
            container = env.sim.data.body_xpos[env.obj_body_id['container']]
            xy_distance = float(np.linalg.norm(position[:2]-container[:2]))
            if task in {'PickPlaceStoveToCounter', 'PickPlaceCounterToStove'}:
                threshold = .07
            else:
                _, halfsize = bbox(target)
                threshold = float(np.linalg.norm(halfsize[:2])*.7)
            result.update(object_container_xy_distance_m=xy_distance,
                          object_container_xy_threshold_m=threshold)
            success = success and xy_distance < threshold
            if task == 'PickPlaceSinkToCounter':
                result['container_fixture_contact_pairs'] = contact_pairs(env, target, env.counter)
                success = success and bool(result['container_fixture_contact_pairs'])
    result['success'] = bool(success and distance > .25)
    return result


def inspect_saved_state(env, task, saved):
    """Forward saved state, independently measure, then refresh native drawer cache.

    No action/physics step is issued. Drawer.update_state only updates Python
    interior-region metadata; reject any mutation of saved physics or controls.
    """
    import numpy as np
    env.sim.set_state_from_flattened(saved)
    env.sim.forward()
    if not np.array_equal(env.sim.get_state().flatten(), saved):
        raise ValueError('Forward changed saved physical state')
    measured = independent_predicate(env, task)
    refreshed = task in DRAWER_TASKS
    if refreshed:
        fields = ('qpos', 'qvel', 'act', 'ctrl', 'qacc_warmstart', 'mocap_pos', 'mocap_quat',
                  'qfrc_applied', 'xfrc_applied', 'userdata')
        before = {name: np.array(getattr(env.sim.data, name), copy=True)
                  for name in fields if hasattr(env.sim.data, name)}
        env.drawer.update_state(env)
        if (not np.array_equal(env.sim.get_state().flatten(), saved)
                or any(not np.array_equal(getattr(env.sim.data, name), value)
                       for name, value in before.items())):
            raise ValueError('Drawer region refresh changed saved physical state or controls')
    native = bool(env._check_success())
    return measured, native, refreshed


def current_proprio(env):
    """Read the eight native sensor expressions directly, without their cache.

    The fixed sensor's eef_quat is the body orientation (xyzw), while eef_pos
    reads the gripper site. Base mat2quat deliberately uses native precision.
    No provider helper or historical Observable is used to derive these values.
    """
    import numpy as np
    from robosuite.utils.transform_utils import mat2quat
    robot, data = env.robots[0], env.sim.data
    if list(robot.arms) != ['right']:
        raise ValueError('Saved proprio audit requires the fixed PandaOmron right arm')
    base = robot.robot_model.base.correct_naming('center')
    quat = np.asarray(data.get_body_xquat(robot.robot_model.eef_name['right']))
    return {
        'robot0_joint_pos': np.array([data.qpos[i] for i in robot._ref_joint_pos_indexes]),
        'robot0_joint_vel': np.array([data.qvel[i] for i in robot._ref_joint_vel_indexes]),
        'robot0_eef_pos': np.array(data.site_xpos[robot.eef_site_id['right']]),
        'robot0_eef_quat': np.array([quat[1], quat[2], quat[3], quat[0]]),
        'robot0_gripper_qpos': np.array([data.qpos[i] for i in robot._ref_gripper_joint_pos_indexes['right']]),
        'robot0_gripper_qvel': np.array([data.qvel[i] for i in robot._ref_gripper_joint_vel_indexes['right']]),
        'robot0_base_pos': np.array(data.site_xpos[env.sim.model.site_name2id(base)]),
        'robot0_base_quat': mat2quat(data.get_site_xmat(base)),
    }


def inspect_proprio(env, arrays, frame):
    import numpy as np
    before = np.asarray(env.sim.get_state().flatten()).copy()
    ctrl = np.array(env.sim.data.ctrl, copy=True)
    checks = {}
    for name, current in current_proprio(env).items():
        key = 'obs__'+name
        if key not in arrays:
            raise ValueError('Saved native proprio field missing: '+name)
        saved = np.asarray(arrays[key][frame])
        current = np.asarray(current)
        if (saved.dtype != current.dtype or saved.shape != current.shape or
                saved.tobytes() != current.tobytes()):
            raise ValueError(f'Saved native proprio differs from current state: {name} frame {frame}')
        checks[name] = dict(dtype=str(current.dtype), shape=list(current.shape),
                            sha256=hashlib.sha256(current.tobytes()).hexdigest(), exact=True)
    if (not np.array_equal(before, env.sim.get_state().flatten()) or
            not np.array_equal(ctrl, env.sim.data.ctrl)):
        raise ValueError('Direct proprio inspection changed saved state or controls')
    return checks


def source_binding(source_id):
    """Select one of the two existing fixed source registries, never fallback."""
    from local_platform.generation import robocasa_sources, robocasa_registry_sources
    matches = [(provider, module) for provider, module in (
        ('robocasa_source_replay', robocasa_sources),
        ('robocasa_registry_source_replay', robocasa_registry_sources))
        if any(item['id'] == source_id for item in module.definitions())]
    if len(matches) != 1:
        raise ValueError('Saved source must bind exactly one fixed RoboCasa provider')
    return matches[0]


def audit(directory, *, max_episodes=32, max_wall_seconds=900):
    import numpy as np
    from local_platform.data_assets.dataset import read_manifest, iter_episodes
    from local_platform.generation.provider_registry import code_identity
    from local_platform.generation.robocasa_sources import read_model
    from local_platform.generation.robocasa_shared.replay import replay_object_scratch, runtime_identity

    if not 0 < max_episodes <= 32 or not 0 < max_wall_seconds <= 1800:
        raise ValueError('Saved-state audit exceeds its bounded scope')
    started = time.monotonic()
    manifest = read_manifest(directory)
    execution = manifest['execution']
    fixed = execution['official_source']
    provider, source_module = source_binding(fixed['source']['id'])
    if (manifest['status'] != 'READY' or not manifest.get('native_success_verified')
            or execution['code_sha256'] != code_identity(provider)):
        raise ValueError('Audit requires the current provider and a READY native-success dataset')
    if (Path(sys.executable).absolute() != Path(execution['python']).absolute()
            or platform.python_version() != execution['python_version']
            or any(importlib.metadata.version(name) != version
                   for name, version in execution['versions'].items())):
        raise ValueError('Audit interpreter or installed packages differ from frozen execution')
    identity = runtime_identity(execution['runtime_root'])
    if identity != execution['robocasa_source_identity']:
        raise ValueError('Native sources differ from the frozen execution')
    source = source_module.source_identity(fixed['source']['id'], execution['runtime_root'], fresh=True)
    if source != fixed:
        raise ValueError('Official source differs from the frozen execution')
    sys.path[:0] = [identity['robocasa']['source_path'], identity['robosuite']['source_path']]
    import robosuite
    import robocasa
    from robocasa.scripts.dataset_scripts.playback_dataset import reset_to
    for name, module in [('robocasa', robocasa), ('robosuite', robosuite)]:
        if Path(module.__file__).resolve() != (Path(identity[name]['source_path'])/name/'__init__.py').resolve():
            raise ValueError('Native imported module differs from frozen source')
    data = Path(source['directory'])/'data'
    kwargs = json.loads((data/'extras/dataset_meta.json').read_text())['env_args']['env_kwargs']
    task = kwargs['env_name']
    if task not in TASKS or task != source['source']['task_id']:
        raise ValueError('Unsupported saved-state task binding')
    selected_episodes = {item['key']: item for item in source['episodes']}
    rows = []
    for index, (metadata, arrays) in enumerate(iter_episodes(directory, manifest)):
        if index >= max_episodes:
            break
        if time.monotonic()-started >= max_wall_seconds:
            raise TimeoutError('Saved-state audit exhausted its wall-time budget')
        provenance = metadata['provenance']
        key = provenance['source_episode']
        if key not in selected_episodes:
            raise ValueError('Saved episode is absent from the fixed source index')
        selected = selected_episodes[key]
        episode = data/'extras'/key
        ep_raw = (episode/'ep_meta.json').read_bytes()
        ep_metadata = json.loads(ep_raw)
        model, _ = read_model(episode/'model.xml.gz')
        if (provenance['source_model_xml_sha256'] != hashlib.sha256(model.encode()).hexdigest()
                or provenance['source_sha256'] != source['source']['sha256']
                or provenance['source_id'] != source['source']['id']
                or provenance['provider'] != provider
                or provenance['recipe_id'] != manifest['recipe_id']
                or provenance['generation_spec_sha256'] != manifest['plan_sha256']
                or provenance['source_episode_metadata_sha256'] != hashlib.sha256(ep_raw).hexdigest()
                or metadata['T'] != selected['steps'] or metadata['task_id'] != task):
            raise ValueError('Saved episode source binding differs')
        if provider == 'robocasa_registry_source_replay':
            if (provenance['bootstrap_assets_sha256'] != source['bootstrap_assets_sha256']
                    or selected['metadata_sha256'] != hashlib.sha256(ep_raw).hexdigest()
                    or selected['fixture_refs'] != ep_metadata['fixture_refs']):
                raise ValueError('Saved registry fixture/bootstrap binding differs')
        elif provenance['semantic_assets_sha256'] != source['semantic_assets_sha256']:
            raise ValueError('Saved sink bootstrap binding differs')
        with np.load(episode/'states.npz', allow_pickle=False) as original:
            if not np.array_equal(original['states'][0], arrays['state__mujoco_flattened'][0]):
                raise ValueError('Saved initial state differs from original source')
        settings = copy.deepcopy(kwargs)
        settings.update(has_renderer=False, has_offscreen_renderer=False, use_camera_obs=False,
                        initialization_noise=None, control_freq=20, horizon=metadata['T']+1,
                        ignore_done=True, seed=int(provenance['seed']))
        with replay_object_scratch(execution['runtime_root']), closing(robosuite.make(**settings)) as env:
            if env.sim is not None or env.load_model_on_init:
                raise ValueError('Unexpected bootstrap simulation')
            reset_to(env, dict(model=model, ep_meta=json.dumps(ep_metadata),
                              states=arrays['state__mujoco_flattened'][0]))
            references = {key: value.name for key, value in env.fixture_refs.items()}
            if references != ep_metadata['fixture_refs'] or references != provenance['fixture_refs']:
                raise ValueError('Saved native fixture binding differs')
            states = []
            for frame in [0, metadata['T']]:
                saved = arrays['state__mujoco_flattened'][frame]
                measured, native, drawer_refreshed = inspect_saved_state(env, task, saved)
                proprio = inspect_proprio(env, arrays, frame)
                recorded = bool(arrays['state__native_success'][frame])
                if measured['success'] != native or native != recorded or native != (frame == metadata['T']):
                    raise ValueError('Independent/native/recorded predicate mismatch: '+key)
                states.append(dict(frame=frame, native_success=native, recorded_success=recorded,
                                   saved_state_forward_unchanged=True,
                                   direct_proprio_fields=proprio,
                                   drawer_region_refreshed_without_physics_change=drawer_refreshed, **measured))
            rows.append(dict(candidate_id=metadata['candidate_id'], source_episode=key,
                             episode_sha256=metadata['sha256'], states=states))
    if not rows:
        raise ValueError('Saved-state audit found no published episodes')
    complete = len(rows) == manifest['accepted_episodes']
    return dict(schema_version='robocasa-saved-predicate-audit.v4', status='passed' if complete else 'partial',
                dataset_sha256=manifest['sha256'], source_manifest_sha256=source['manifest_sha256'],
                provider_sha256=execution['code_sha256'], native_source_identity=identity,
                task_id=task, episodes=rows,
                interpreter=execution['python'], python_version=execution['python_version'],
                installed_versions=execution['versions'], all_published_episodes_checked=complete,
                seconds=time.monotonic()-started,
                scope='Saved initial/final states only; official reset may settle bootstrap scenes before source restore; then fresh forward, eight exact direct-native proprio fields, independent geometry/contact/distance/joint checks, state-preserving drawer-region refresh and original native predicate; no source-action replay or rendering')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset_directory', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--max-episodes', type=int, default=32)
    parser.add_argument('--max-wall-seconds', type=int, default=900)
    args = parser.parse_args()
    if args.report.exists():
        parser.error('Use a new report path; existing audit evidence is retained')
    os.environ['CUDA_VISIBLE_DEVICES'] = ''
    os.environ['MUJOCO_GL'] = 'egl'
    os.environ['LIBGL_ALWAYS_SOFTWARE'] = '1'
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from local_platform.data_assets.dataset import atomic_json
    result = audit(args.dataset_directory, max_episodes=args.max_episodes,
                   max_wall_seconds=args.max_wall_seconds)
    result['auditor_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    atomic_json(args.report, result)
    print(json.dumps(dict(status=result['status'], episodes=len(result['episodes']),
                          all_published_episodes_checked=result['all_published_episodes_checked'])))


if __name__ == '__main__':
    main()
