# Native Isaac Lab Cartpole runtime

Historical runtime: Cartpole is retired from the active catalog. On 2026-10-23,
the local Cartpole assets and separate `.runtimes/isaacsim-6.2` installation
were removed; their build/shader caches and logs were retained. The existing
`.runtimes/envs/isaaclab` environment and editable source remain because OFT borrows
its modern Torch interpreter for CPU weight conversion. The specifications and
commands below are retained for rebuilding that environment and old experiments;
they do not indicate current benchmark support. See the
[cleanup record](../../../docs/validation/validation-retired-runtime-cleanup.json).

This is a scoped runtime for `Isaac-Cartpole-Direct`, using the upstream task's
authored `isaacsim_physx` and `newton_mjwarp` presets. It is not a complete
Isaac Lab training environment and does not enable untested tasks or solvers.

The official [NVIDIA installation instructions](https://build.nvidia.com/playbooks/isaac/instructions)
identify commit `4b081ff69eee56bb65137b762f2d265eb92ec36e` on `release/3.0.0`
for Isaac Sim 6.2. The older Isaac Lab 3.0 EA source targets Isaac Sim 6.1 and
is not used here. The pinned source's package versions are `isaaclab==27.2.0`
and `isaaclab-tasks==25.1.0`; those package numbers differ from the branch name.

Run:

```bash
scripts/setup/setup_runtimes.sh isaacsim-6.2
scripts/setup/setup_isaaclab.sh
```

The second command creates `.runtimes/sources/isaaclab-source`, `.runtimes/envs/isaaclab`,
and `.runtimes/assets/isaaclab` in this project. It independently copies the
existing 23 GB Isaac Sim site-packages tree (copy-on-write when supported),
then adds exact tested dependencies. No hardlinks or shared system-site-packages
are used. The existing `.runtimes/isaacsim-6.2` environment remains unchanged.
Allow roughly 24 GB for this runtime, plus package download/cache storage.

The scoped dependency additions are frozen in `requirements.txt`;
`installed-packages.txt` is an inventory of the validated machine, including
its editable source paths, rather than a portable installation command.
Isaac Sim 6.2.0.0, Newton 1.6.1, Torch 2.11.0 and Warp 1.17.0 follow the
official pinned source. Numba 0.63.1 keeps Isaac Sim's llvmlite 0.46.0 requirement.
The setup script uses the PyPI index for additions and never enables uv's
unsafe-best-match index mode.

`source.json` freezes the source revision and five official Isaac Sim 6.2 USD/
texture assets by URL and SHA-256. The runtime checks these before each run,
sets `ISAACSIM_ASSET_ROOT` to this project-local asset directory before task imports,
and rejects tracked source modifications or hash mismatches. Upstream native
MDL materials come from the installed Isaac Sim renderer.

Execution uses one CUDA environment. Random actions have an independent
per-episode Torch generator; reset seeds are `seed + episode`. The zero policy
applies zero normalized actions. Both policies are environment checks, not
trained model evaluations. Native control period is 1/60 second, physics dt
is 1/120 second, and the task's native horizon is 300 control steps (5 seconds).

Recording attaches an auxiliary native RTX camera, preserving the native
4-element state observation, action scale, reward, reset distribution and
termination rules. Every frame read verifies that it did not change physics
step count, joint positions or velocities. Native same-step autoreset is
preserved: terminal trajectory samples use `extras.final_obs`, and recording
omits the post-autoreset frame rather than showing the next episode as a
terminal image. A platform cutoff before the native horizon has `success=null`.
Success at the native horizon means survival as defined by the native task;
it is not a model benchmark score.

Kit shutdown is registered with the worker and happens after result and media
files are saved. Headless native rendering needs a working NVIDIA driver and
host GPU access; sandbox GPU failures do not prove an unavailable runtime.

`validation.json` records six successful native runs on the RTX4090: both
presets in none and video modes (60 actions / 120 physics steps / 1 second),
plus two random-action horizon episodes per backend with preview. Each video
contains 21 native 640×480 RGB frames, fully decoded as H.264. Each backend's
61 recorded states and cumulative reward exactly matched its no-capture run.
The random episodes reached the native 300-action horizon with seeds 7 and 8,
and the terminal observation/autoreset handling was exercised. The setup
script was rerun successfully; `uv pip check` passed for all 211 packages.
