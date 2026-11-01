Internal handoff contract
=========================

`python -m local_platform.model_generation.worker --request PATH --output-dir DIR`
accepts the existing resource-evaluation request plus a `model_generation` object:
`schema_version=model-rollout-request.v1`, `plan_id`, `attempt_id`,
`source_family_id`, `split`, `max_storage_bytes`, `minimum_free_bytes`, and
`implementation_sha256=contract.implementation_identity()`.

The original evaluation result gains `model_rollout`. Its status is `COMPLETE`
only for full SUCCESS or natural horizon TASK_FAILURE; errors/cancellation are
DIAGNOSTIC. Recording does not grant training compatibility or an official score.
Each attempt owns a new `rollout/` directory and cannot overwrite one. Frames are
bounded NPZ numeric arrays; transitions retain raw/applied actions and native/RPC
evidence. Both cameras and integration state are recorded at all T+1 boundaries.

`dataset.validate_rollout(attempt_directory, expected=None, require_complete=True)`
checks all bytes, numeric arrays, alignment and outcome; returns the report.
`expected` is a subset of identity fields to compare exactly. Report includes
plan/attempt/source family/split/implementation/model/weights/instance/snapshot/
contract/policy-seed identities, steps, frames, outcome, manifest and complete
file inventory (paths relative to the attempt directory).
`dataset.iter_transitions(directory, expected=None)` yields observation, action,
next_observation, with arrays loaded without pickle.

Control service owns persistent attempts, cancellation/restart, cumulative plan
budgets, idempotent publication, split reservation and references. It must run
the existing evaluation result validator too, recheck the frozen recording
identity, copy validated COMPLETE output to an independent published directory,
then validate that copy before binding a new data asset. No legacy successful
demonstration publisher or contract is changed. Abruptly killed attempts without
a final manifest are incomplete diagnostics and must never be published.

The CPU checker CLI accepts optional `--preview-frame N` (0 through steps).
It first performs the same complete binding/byte/numeric validation, then returns
the usual report with `preview`: frame, width, height, agentview_png_base64,
wrist_png_base64, display_orientation=`native_top_left_rgb`,
stored_orientation=`model_input_rotated_180`, conversion=`rotate_180`.
Both PNGs reverse the stored model-input rotation for native camera display.
Each PNG is at most 256 KiB, the whole JSON response at most 1 MiB. Invalid frame,
changed identity/files or incomplete attempts return `{ok:false,error}` and exit
1. The usual CPU/address-space limits remain, with a parent wall deadline too.
