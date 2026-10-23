# SimplerEnv native integration

The source and ManiSkill2 real2sim submodule are pinned in `source.json`.
`generate_catalog.py` reproduces 25 official prepackaged aliases and 47 native
scene registrations. The 72 selectable entries share underlying tasks; they are
not 72 independent benchmark tasks.

`generate_protocols.py` expands the 21 pinned official shell recipes with a
record-only Python shell function. It runs no policy and downloads no weights.
It preserves upstream argument parsing and deduplicates policy/checkpoint
repetitions, yielding 437 environment presets: 256 visual matching, 177 variation
aggregation and 4 Bridge presets. `protocol-presets.json` retains script hashes,
environment settings, robot, frequencies, camera/overlay settings and the full
initial-state grid. `simpler_preset` accepts only an id bound to the chosen native
task. Episodes select grid indices `(seed + episode) % grid_size`; running one
episode does not evaluate the entire grid.

Install with `bash scripts/setup/setup_simpler.sh`. SAPIEN 2.2.2 uses its own Python
3.10 environment; it is separate from ManiSkill 3 and RoboTwin. Setuptools is
pinned because this SAPIEN release imports `pkg_resources`. The native runtime
probe requires a reachable NVIDIA GPU, a real SAPIEN renderer, clean pinned
sources, tracked scene assets and all expected native registrations.

Verified on this host (RTX 4090, driver 595.99.02): all 72 entries completed a
native reset and one zero-action step. Nine representative Google Robot/WidowX
tasks also completed two steps. All three protocol families completed a separate
native process with two steps and JSON receipts. Evidence is in
`.local-data/benchmark-validation/simpler-all`, `simpler-selected`, and
`simpler-protocols`. This is environment validation, not a model score, complete
437-preset validation, or a complete official evaluation grid.

The adapter passes `options={}` to native resets because the two alternate-camera
classes require a mapping. It copies reset options before passing them upstream,
which can mutate values into NumPy arrays; the recorded protocol remains JSON
serializable. No upstream tracked source was modified.
