# RoboTwin randomized semantic recording

This unit changes only the `move_playingcard_away.randomized` and
`place_container_plate.randomized` script recipes to
`robotwin_semantic_roles_expert` release `1.1.0`. Fresh current-identity small
batches (2 per task) and formal batches (20/23 cards, 20/32 placement) passed
native execution, full-array and independent saved-predicate audits. The 15
formal rejections remain recorded. See [phase five evidence](../validation/validation-generation-robotwin-formal20-phase5-20261027.json).
Old small-batch evidence does not open these new identities.

The new module keeps a private copy of the candidate orchestration and imports
unchanged `RecordingScene`, observation/drive readers and budget/publication
helpers. The copy is intentional: adding hooks to the shared recorder would
invalidate unrelated providers. No native expert, controller, action, success
threshold, physics step, image transform or candidate budget is changed.

After native setup, the recorder maps the exact task-owned objects
`env.playingcards.actor`, `env.container.actor` and `env.plate.actor` to the
frozen actor list. Each role must match exactly one object handle, and separate
roles must refer to separate actors. Actor names are consistency checks, never
selectors. Unrelated actors may have duplicate names, including an alternate
bowl or cup. Before every physics command, at every observation and both endpoints the
recorder rejects changed membership,
role handles, wrapper objects, names or declared model IDs. A reordered scene
query is allowed because the recorded list order remains fixed.

`profile.semantic_objects` stores role-to-index values;
`semantic_object_bindings` records the native attribute, model name and ID.
`state__actor_pose_wxyz` remains the original float32 world actor-origin pose.
The new `state__gripper_command_cache` is float64 `[left, right]` at all T+1
recorded frames. It contains the native normalized command caches used by
`is_*_gripper_open`, not measured joint positions or drive-target estimates.
Finite floating scalars in [0,1] are required, with no clipping. Conversion
preserves native float32/float64 values; a scalar-promotion discrepancy at the
strict `> 0.8` comparison is rejected instead of rounded away.

`profile.predicate_endpoints` binds initial and final native success, poses and
cache values to frame indices and simulation timestamps. The final snapshot is
taken after the expert returns and the last pending observation window flushes.
If a logical cache change after the last physical step no longer matches the
saved frame, the candidate is rejected; no state replacement or invented step
repairs it. The source predicates use actor origins: cards require `abs(x) >
0.23`, and plate placement requires componentwise float32 position differences
strictly below `[0.05, 0.05, 0.03]`. Both require both native caches `> 0.8`.
No functional-point transform or table-height correction belongs in these
success formulas.

The focused saved-state audit checks the frozen recipe/provider/source and
report/dataset bindings, role metadata, frame/cache precision and both endpoint
predicates independently. It is not a new physical replay, a proof of every
intermediate success condition, or the complete RGB/command readback. Existing
full-array checks remain required. New scope does not claim a new full asset
closure: the existing pinned native source and RoboTwin asset checks still
apply, and no model geometry or asset bytes are changed by this unit.

Clock verification uses the pinned task's `1 / 250` second request after the
native SAPIEN 3 binary32 timestep conversion: `0.004000000189989805` seconds.
The stored frequency must exactly equal its reciprocal,
`249.99998812563774` Hz, and every frame timestamp must equal the recorder's
rounded cumulative physical-step count times that timestep in nanoseconds.
There is no frequency or timestamp tolerance. The first small batch exposed
an audit-only assumption of exactly `250` Hz; its failed audit and original
execution remain historical evidence, and the corrected check does not change
native physics or make that stopped window a completed two-recipe validation.

The two recipe identities change explicitly. Other recipes and the old 19
selected-provider hashes must remain unchanged. The global worker hash changes
because the new module and registration are included, so new plans must freeze
that hash; original execution reports retain their actual old hash. No existing
capability record is edited to pretend the new recorder has native evidence.
