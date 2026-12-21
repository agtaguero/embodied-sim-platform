"""Call the locked RoboCasa evaluator through its policy endpoint.

The original eval_env owns reset, preprocessing, chunk consumption, success,
statistics and video recording. Passive observers record initial-state identity
and sample existing camera and end-effector observations.
"""
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np

from ..evaluation_protocols import digest, get_protocol
from .observations import SCHEMA as OBSERVATION_SCHEMA, SampledObservations


def load_evaluator(source):
    source = Path(source).resolve(strict=True)
    protocol = get_protocol("robocasa-target50-pretrain.v2")
    pinned = next(row for row in protocol["sources"] if row["id"] == "robocasa-openpi")
    relative = "examples/robocasa/main.py"
    expected = next(row["sha256"] for row in pinned["files"] if row["path"] == relative)
    path = source / relative
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError("Official RoboCasa evaluator differs from its locked source")
    root = Path(__file__).resolve().parents[2]
    source_spec = json.loads((root / "config/runtime-specs/policy-pi05-robocasa/source.json").read_text())
    client_root = source / "packages/openpi-client/src"
    for row in source_spec["files"]:
        if row["path"].startswith("packages/openpi-client/src/"):
            if hashlib.sha256((source / row["path"]).read_bytes()).hexdigest() != row["sha256"]:
                raise ValueError("Official policy-client source changed: " + row["path"])
    for name, module in tuple(sys.modules.items()):
        if name == "openpi_client" or name.startswith("openpi_client."):
            expected_path = client_root / (name.replace(".", "/") + ("/__init__.py" if name == "openpi_client" else ".py"))
            if Path(getattr(module, "__file__", "")).resolve() != expected_path:
                raise ValueError("Policy client was imported from another source: " + name)
    sys.path.insert(0, str(client_root))
    spec = importlib.util.spec_from_file_location("_robocasa_native_reference", path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # Keep the verified official source tree immutable.
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


class PolicyClient:
    def __init__(self, policy, record_first=False):
        from local_platform.native.evaluation_warmup import NativeActionGate
        self.gate = NativeActionGate.from_environment()
        self.policy = policy
        self.record_first = record_first
        self.first_chunk = None

    def infer(self, inputs):
        if self.gate and not self.gate.activated:
            self.policy.wait_until_ready()
            self.gate.before_inference()
        actions = self.policy.predict_native(inputs)
        if self.record_first or (self.gate and not self.gate.recorded and self.first_chunk is None):
            self.first_chunk = actions.copy()
            self.record_first = False
        return {"actions": actions}


def initial_state(environment):
    """Read the state returned by the native reset, without reset/step/RNG calls."""
    from .native import safe_json
    native = environment.unwrapped.env
    xml = native.sim.model.get_xml()
    state = np.asarray(native.sim.get_state().flatten(), dtype='<f8')
    if not isinstance(xml, str) or not xml or state.ndim != 1 or not state.size or not np.isfinite(state).all():
        raise ValueError('Native reset did not expose a finite simulator state and model XML')
    value = {'schema': 'robocasa-native-initial-state.v1',
             'xml_sha256': hashlib.sha256(xml.encode()).hexdigest(),
             'sim_state_sha256': hashlib.sha256(state.tobytes()).hexdigest(),
             'sim_state_size': state.size, 'sim_state_dtype': 'float64_le',
             'episode_metadata_sha256': digest(safe_json(native.get_ep_meta())),
             'numpy_rng_sha256': digest(safe_json(np.random.get_state())),
             'environment_rng_sha256': digest(safe_json(native.rng.bit_generator.state)),
             'native_timestep': int(native.timestep)}
    return {**value, 'initial_state_sha256': digest(value)}


def initial_states(output, task_id, split, episodes):
    path = Path(output) / 'native-initial-states' / (task_id + '.json')
    if path.resolve(strict=True) != path or path.stat().st_size > 1024 * 1024:
        raise ValueError('Native initial-state evidence must be a bounded local file')
    value = json.loads(path.read_text())
    rows = value['episodes']
    if (value.get('task_id') != task_id or value.get('split') != split or len(rows) != episodes
            or [row['episode_index'] for row in rows] != list(range(episodes))):
        raise ValueError('Native initial-state evidence differs from requested trials')
    for row in rows:
        payload = {k: v for k, v in row.items() if k not in {'episode_index', 'initial_state_sha256'}}
        hashes = ('xml_sha256', 'sim_state_sha256', 'episode_metadata_sha256', 'numpy_rng_sha256', 'environment_rng_sha256')
        if (set(payload) != {'schema', 'sim_state_size', 'sim_state_dtype', 'native_timestep', *hashes}
                or payload['schema'] != 'robocasa-native-initial-state.v1'
                or payload['sim_state_dtype'] != 'float64_le'
                or type(payload['sim_state_size']) is not int or payload['sim_state_size'] <= 0
                or type(payload['native_timestep']) is not int or payload['native_timestep'] < 0
                or any(not isinstance(payload[key], str) or not re.fullmatch('[0-9a-f]{64}', payload[key]) for key in hashes)
                or digest(payload) != row['initial_state_sha256']):
            raise ValueError('Native initial-state evidence checksum differs')
    return rows, str(path.relative_to(output))


def task_result(output, task_id, split, episodes):
    """Read native stats and filenames; never infer success from platform actions."""
    roots = list((Path(output) / "evals_1.5" / split / task_id).glob("*/stats.json"))
    if len(roots) != 1:
        raise ValueError("A complete, unique native stats.json is required")
    stats_path = roots[0]
    stats = json.loads(stats_path.read_text())
    if type(stats.get("num_episodes")) is not int or stats["num_episodes"] != episodes:
        raise ValueError("Native episode count differs from the requested trials")
    states, states_path = initial_states(output, task_id, split, episodes)
    rows = []
    for index in range(episodes):
        matches = list(stats_path.parent.glob(f"rollout_{index}_*.mp4"))
        if len(matches) != 1 or matches[0].name not in {f"rollout_{index}_success.mp4", f"rollout_{index}_failure.mp4"}:
            raise ValueError("Native episode requires one unambiguous result video")
        video = matches[0]
        if not video.is_file() or video.is_symlink() or not video.stat().st_size:
            raise ValueError("Native result video is missing or empty")
        rows.append({"episode_index": index, "initial_state_sha256": states[index]["initial_state_sha256"], "success": video.stem.endswith("_success"),
                     "video": str(video.relative_to(output)), "video_decode_verified": False})
    successes = sum(row["success"] for row in rows)
    if stats.get("success_rate") != successes / episodes:
        raise ValueError("Native stats and per-episode video outcomes disagree")
    return {"task_id": task_id, "split": split, "completed_episodes": episodes,
            "successes": successes, "episodes": rows, "stats": stats,
            "stats_path": str(stats_path.relative_to(output)), "initial_states_path": states_path}


def asset_identity(project, *, verify_assets=True):
    from .. import robocasa_assets
    binding = json.loads((Path(project) / 'config/runtime-specs/robocasa/assets.json').read_text())
    if binding.get('schema') != 'robocasa-installed-assets-binding.v1' or binding.get('manifest') != robocasa_assets.MANIFEST:
        raise ValueError('RoboCasa native asset manifest binding differs')
    installation = (Path(project) / '.runtimes').resolve().parent
    if not verify_assets:
        if summary := binding.get('link_free_summary'):
            from ..native.input_identity import file_identity
            manifest = installation / robocasa_assets.MANIFEST
            if (manifest.resolve(strict=True) != manifest or manifest.stat().st_size > robocasa_assets.MAX_MANIFEST_BYTES
                    or file_identity(manifest)['sha256'] != binding['manifest_sha256']):
                raise ValueError('Native asset manifest differs from its pinned SHA256')
            trees = {}
            for name, relative in robocasa_assets.TREES.items():
                tree = installation / relative
                if tree.resolve(strict=True) != tree or not tree.is_dir():
                    raise ValueError('Expected an ordinary installed asset directory: ' + relative)
                trees[name] = {'relative_path': relative, 'path': str(tree), 'resolved_path': str(tree)}
            return {'manifest_path': str(manifest), 'manifest_sha256': binding['manifest_sha256'],
                    'trees': trees, 'file_count': summary['file_count'], 'size_bytes': summary['size_bytes'],
                    'content_digest': summary['content_digest'], 'assets_verified': False}
        return robocasa_assets.identity(installation, expected_manifest_sha256=binding['manifest_sha256'],
                                       fresh=False, portable=True)
    portable = os.environ.get('SIM_PLATFORM_FROZEN_SOURCE_LAYOUT') == 'robocasa-native/pretrain-v4'
    model = os.environ.get("SIM_PLATFORM_FROZEN_MODEL_ROOT")
    if portable and model:
        from ..native.input_stamp import SOURCE_RECEIPT, replica_seal
        receipt_path = Path(model).parent / SOURCE_RECEIPT
        if receipt_path.exists():
            # The trusted initializer writes this file after checking the exact published
            # source package. unpack() authenticated each asset against this pinned manifest.
            if (receipt_path.is_symlink() or not receipt_path.is_file() or receipt_path.stat().st_size > 4096
                    or not os.statvfs(receipt_path).f_flag & os.ST_RDONLY):
                raise ValueError("Expected a read-only evaluation source receipt")
            receipt = json.loads(receipt_path.read_bytes())
            source = Path(receipt["directory"])
            mounts = {**robocasa_assets.TREES, "inventory": str(Path(robocasa_assets.MANIFEST).parent)}
            if (not source.is_absolute() or source != receipt_path.parent / "source"
                    or source.resolve(strict=True) != source
                    or receipt["binding"]["layout"] != "robocasa-native/pretrain-v4"
                    or not os.statvfs(source).f_flag & os.ST_RDONLY):
                raise ValueError("RoboCasa evaluation source is not the published read-only layout")
            for area, relative in mounts.items():
                mounted = installation / relative
                if not mounted.samefile(source / area) or not os.statvfs(mounted).f_flag & os.ST_RDONLY:
                    raise ValueError("RoboCasa native mount differs from the verified evaluation source")
            summary = robocasa_assets.identity(installation, expected_manifest_sha256=binding["manifest_sha256"],
                                               fresh=False, portable=True)
            if replica_seal(source, "source", receipt["binding"], str(installation)) != receipt["seal"]:
                raise ValueError("RoboCasa assets changed after verified publication")
            return {**summary, "assets_verified": True}
    return robocasa_assets.identity(installation, expected_manifest_sha256=binding['manifest_sha256'],
                                   fresh=True, portable=True)


def inspect_sequence(source_path, task_ids, split, seed, *, verify_assets=True):
    """Freeze shared runtime bytes once, plus ordered task-specific horizons.

    This is invocation-local reuse, never a cache across preflight or launch.
    The worker independently reconstructs and compares the entire identity.
    """
    from .native import inspect_runtime
    from ..runners.robocasa import catalog
    if split not in {"pretrain", "target"} or type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("An explicit native split and uint32 seed are required")
    if not task_ids or len(set(task_ids)) != len(task_ids):
        raise ValueError("A nonempty ordered set of distinct tasks is required")
    registered = {row["id"]: row for row in catalog("robocasa")["tasks"]}
    tasks = []
    for task_id in task_ids:
        task = registered.get(task_id)
        if not task or not task["protocol_available"]:
            raise ValueError(f"No official registered task/split: {task_id}/{split}")
        tasks.append({"task_id": task_id, "horizon": task["max_episode_steps"]})
    source, _, identity = inspect_runtime(source_path, task_ids[0], split)
    runtime = {key: value for key, value in identity.items()
               if key not in {"schema", "task_id", "horizon", "split", "gym_kwargs"}}
    # The original evaluator passes only split/seed, preserving Gym defaults.
    return source, {"schema": "robocasa-official-sequence-runtime.v2", "runtime": runtime,
                    "assets": asset_identity(Path(__file__).resolve().parents[2], verify_assets=verify_assets),
                    "observation_schema": OBSERVATION_SCHEMA,
                    "tasks": tasks, "split": split, "gym_kwargs": {"split": split, "seed": seed},
                    "constructor": "unchanged upstream Gym defaults except split and seed"}


def evaluate(source_path, evaluator_source, configurations, policy, output, *, split="pretrain", seed=7,
             expected_identities=None, on_first_action=None):
    """One original task sequence with continuous native NumPy and policy RNG.

    eval_main's pinned Args lacks the task_soup field it reads. We therefore
    pass the explicitly frozen task list to its unchanged eval_env entry point.
    A retry must restart this whole sequence in fresh native/policy processes.
    """
    from .native import _load, private_object_xml
    if split not in {"pretrain", "target"} or type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("An explicit native split and uint32 seed are required")
    if not configurations or len({row["task_id"] for row in configurations}) != len(configurations):
        raise ValueError("A nonempty ordered set of distinct tasks is required")
    output = Path(output).resolve(strict=True)
    if (output / "evals_1.5").exists():
        raise ValueError("Native evaluation output must be fresh; old stats cannot skip a task")
    for row in configurations:
        if type(row["episodes"]) is not int or not 1 <= row["episodes"] <= 50:
            raise ValueError("Native num_trials must be in [1,50]")
    source, identity = inspect_sequence(source_path, [row["task_id"] for row in configurations], split, seed)
    if expected_identities is not None and expected_identities != identity:
        raise ValueError("Native RoboCasa runtime changed since preflight")
    gym = _load(source, {**identity["runtime"], **identity["tasks"][0], "split": split})
    evaluator = load_evaluator(evaluator_source)
    client = PolicyClient(policy, record_first=on_first_action is not None)
    evaluator._websocket_client_policy = SimpleNamespace(WebsocketClientPolicy=lambda *_: client)
    # Return the original Gym results. Never request an extra reset, step or render.
    owned, states = [], []
    def make(*args, **kwargs):
        env = gym.make(*args, **kwargs)
        owned.append(env)
        reset, step = env.reset, env.step
        def observed_reset(*reset_args, **reset_kwargs):
            result = reset(*reset_args, **reset_kwargs)
            index = len(states)
            states.append({'episode_index': index, **initial_state(env)})
            observations.reset(result[0], index)
            return result
        def observed_step(*step_args, **step_kwargs):
            result = step(*step_args, **step_kwargs)
            if client.first_chunk is not None:
                action = step_args[0]
                components = ("action.end_effector_position", "action.end_effector_rotation", "action.gripper_close",
                              "action.base_motion", "action.control_mode")
                applied = np.concatenate([action[key] for key in components]).astype("<f8")
                chunk = client.first_chunk
                if chunk.shape != (50, 12) or not np.array_equal(applied, chunk[0]):
                    raise ValueError("Native action differs from the first verified checkpoint command")
                if client.gate:
                    client.gate.after_step(applied)
                receipt = {"task_id": observations.task_id, "shape": list(chunk.shape),
                                 "native_component_sizes": {key: int(np.size(action[key])) for key in components},
                                 "actions_sha256": policy.last_forward["actions_sha256"],
                                 "first_action_sha256": hashlib.sha256(applied.tobytes()).hexdigest(),
                                 "model_identity": policy.last_forward["identity_sha256"]}
                if on_first_action:
                    on_first_action(receipt)
                client.first_chunk = None
            observations.advance(result[0], result[4]["success"])
            return result
        env.reset = observed_reset
        env.step = observed_step
        return env
    evaluator.gym = SimpleNamespace(make=make)
    np.random.seed(seed)  # eval_main seeds once before all tasks, never per reset.
    tasks = []
    for row, task in zip(configurations, identity["tasks"], strict=True):
        observations = SampledObservations(output, row["task_id"], task["horizon"])
        owned.clear()
        states.clear()
        try:
            with private_object_xml(source):
                evaluator.eval_env(row["task_id"], split, str(output), row["episodes"], 224, 5,
                                   "owned-stdio-policy", 0, seed)
        except BaseException as error:
            for env in owned:
                try:
                    env.close()
                except Exception as cleanup:
                    raise error from cleanup
            raise
        if len(states) != row['episodes']:
            raise ValueError('Native evaluator reset count differs from requested trials')
        evidence = output / 'native-initial-states' / (row['task_id'] + '.json')
        evidence.parent.mkdir(exist_ok=True)
        with evidence.open('x') as stream:
            json.dump({'task_id': row['task_id'], 'split': split, 'episodes': states}, stream, allow_nan=False)
        tasks.append(task_result(output, row["task_id"], split, row["episodes"]))
    return {"schema": "robocasa-native-reference.v1", "tasks": tasks, "seed": seed,
            "split": split, "runtime_identities": identity,
            "completed_episodes": sum(row["completed_episodes"] for row in tasks),
            "successes": sum(row["successes"] for row in tasks),
            "evaluator": "examples/robocasa/main.py:eval_env",
            "official_score_available": False, "reference_pipeline_conformance": "NOT_VERIFIED"}
