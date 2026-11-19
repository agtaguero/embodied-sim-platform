"""Task-owned actor handles and native gripper-cache validation."""
from __future__ import annotations

from functools import wraps

import numpy as np

from ..robotwin_shared.expert import observation_frame
from .contract import SCHEMA, TASK_ROLES

def _model_id(value, allowed):
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)) or int(value) not in allowed:
        raise ValueError("Invalid native semantic model identity")
    return int(value)

def _guarded(method):
    """An expert catching a recording error cannot later resurrect a candidate."""
    @wraps(method)
    def run(self, *args, **kwargs):
        if self.failure is not None:
            raise self.failure
        try:
            return method(self, *args, **kwargs)
        except Exception as exc:
            self.failure = exc
            raise
    return run

class SemanticState:
    """Bind native object handles, never names or assumed creation order."""
    schema = SCHEMA

    def __init__(self, env, task, entities, actors):
        if task not in TASK_ROLES:
            raise ValueError("Unregistered semantic task")
        self.failure = None
        self.env, self.task, self.entities, self.actors = env, task, entities, tuple(actors)
        if not self.actors or len({id(a) for a in self.actors}) != len(self.actors):
            raise ValueError("Native actor handles must be unique")
        self.names = tuple(a.get_name() for a in self.actors)
        self.wrappers = {role: getattr(env, role) for role in TASK_ROLES[task]}
        self.objects = {}
        for role, wrapper in self.wrappers.items():
            matches = [i for i, actor in enumerate(self.actors) if actor is wrapper.actor]
            if len(matches) != 1:
                raise ValueError("Semantic role must match exactly one native actor handle")
            self.objects[role] = matches[0]
        if len(set(self.objects.values())) != len(self.objects):
            raise ValueError("Semantic roles must refer to distinct actors")
        self.bindings = self._bindings()
        self.verify()

    def _bindings(self):
        if self.task == "move_playingcard_away":
            models = {"playingcards": ("081_playingcards", _model_id(self.env.playingcards_id, {0, 1, 2}))}
        else:
            model = self.env.actor_name
            allowed = {"002_bowl": {1, 2, 3, 5}, "021_cup": {1, 2, 3, 4, 5, 6, 7}}
            if model not in allowed:
                raise ValueError("Invalid container model identity")
            models = {"container": (str(model), _model_id(self.env.container_id, allowed[model])),
                      "plate": ("003_plate", _model_id(self.env.plate_id, {0}))}
        bindings = {}
        for role, (name, model_id) in models.items():
            if self.actors[self.objects[role]].get_name() != name:
                raise ValueError("Native task object name differs from its declared model")
            bindings[role] = {"attribute": role + ".actor", "actor_name": name, "model_id": model_id}
        return bindings

    @_guarded
    def verify(self):
        current = tuple(self.env.scene.get_all_actors())
        if (len(current) != len(self.actors) or len({id(a) for a in current}) != len(current)
                or {id(a) for a in current} != {id(a) for a in self.actors}
                or tuple(a.get_name() for a in self.actors) != self.names):
            raise ValueError("Native actor membership or names changed during recording")
        for role, index in self.objects.items():
            wrapper = getattr(self.env, role)
            if wrapper is not self.wrappers[role] or wrapper.actor is not self.actors[index]:
                raise ValueError("Native semantic role changed during recording")
        if self._bindings() != self.bindings:
            raise ValueError("Native semantic model identity changed during recording")

    @_guarded
    def cache(self):
        values = []
        for side in ("left", "right"):
            value = np.asarray(getattr(self.env.robot, side + "_gripper_val"))
            if (value.shape != () or value.dtype.kind != "f" or value.dtype.itemsize not in (4, 8)
                    or not np.isfinite(value).all() or not 0 <= float(value) <= 1):
                raise ValueError("Native gripper command cache must be a finite floating scalar in [0,1]")
            converted = float(value)
            # float64 preserves float32/64 values exactly. Reject a native
            # scalar-promotion discrepancy at the strict threshold, not round it.
            if bool(getattr(self.env.robot, "is_" + side + "_gripper_open")()) != (converted > .8):
                raise ValueError("Native gripper-cache comparison precision differs")
            values.append(converted)
        return np.asarray(values, dtype=np.float64)

    @_guarded
    def capture(self):
        self.verify()
        frame = observation_frame(self.env, self.entities, self.actors)
        self.verify()
        frame["state__gripper_command_cache"] = self.cache()
        return frame

    @_guarded
    def endpoint(self, frame, frame_index, sim_time_ns):
        self.verify()
        cache = self.cache()
        recorded = frame["state__gripper_command_cache"]
        if recorded.dtype != np.float64 or recorded.shape != (2,) or not np.array_equal(cache, recorded):
            raise ValueError("Native endpoint cache differs from the saved physical frame")
        poses = frame["state__actor_pose_wxyz"]
        if poses.dtype != np.float32 or poses.shape != (len(self.actors), 7) or not np.isfinite(poses).all():
            raise ValueError("Invalid saved native actor pose shape/precision")
        objects = {}
        for role, index in self.objects.items():
            pose = self.wrappers[role].get_pose()
            raw = np.asarray([*pose.p, *pose.q])
            if raw.dtype != np.float32 or raw.shape != (7,) or not np.array_equal(raw, poses[index]):
                raise ValueError("Native endpoint role pose differs from its saved physical frame")
            objects[role] = raw.tolist()
        success = bool(self.env.check_success())
        self.verify()
        if not np.array_equal(cache, self.cache()):
            raise ValueError("Native predicate changed the gripper cache")
        return {"frame_index": int(frame_index), "sim_time_ns": int(sim_time_ns),
                "native_success": success, "gripper_command_cache": cache.tolist(),
                "object_pose_wxyz": objects}
