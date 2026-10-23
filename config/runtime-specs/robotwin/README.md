# RoboTwin 2.0 native environment checks

The catalog contains all 50 tasks from the pinned official `env_cfg/eval/all_tasks.yml`.
`generate_catalog.py` derives the catalog, native horizons and object requirements
from the official source. `source.json` records the exact RoboTwin, cuRobo and
runtime asset revisions. No demonstration datasets or policy weights are needed.

Use `ROBOTWIN_CUDA_HOME=/usr/local/cuda-12.8 scripts/setup/setup_robotwin.sh geometry`
for the five clean tasks constructed from geometric primitives, or replace
`geometry` with `assets` to download all objects and background textures.
Installation needs a CUDA toolkit, NVIDIA GPU access, Git, uv and aria2. It creates
an independent Python 3.11 environment under `.runtimes/robotwin`, installs the
exact versions in `requirements.lock`, and compiles pinned cuRobo 0.7.8 against
PyTorch 2.7.1. This tested stack uses PyTorch 2.7.1+cu126; it does not claim to be
the upstream-recommended PyTorch 2.4.1 stack. The source is not patched.

cuRobo uses an exact Git revision with a sparse checkout excluding demo assets.
`SETUPTOOLS_SCM_IGNORE_VCS_ROOTS` disables setuptools-scm's optional Git file
enumeration during packaging, avoiding a fetch of unused demo assets. The native
CUDA extensions and runtime configurations remain included. The official
`scripts/update_embodiment_config_path.py` generates six robot configurations
from the official asset templates with this checkout's absolute path.

`download_assets.py` installs robot assets first, then downloads the independent
object and background archives concurrently with 16 resumable HTTP connections
each. Per-archive file locks cover download, complete SHA256 and byte-size
verification, extraction and completion recording, preventing competing writers.
Downloads are automatically verified and extracted when complete.
Connections below 16 KiB/s are retried; 180 seconds without an archive write
triggers a graceful aria2 stop and reconnection from the saved control file.
There are at most eight attempts per archive. Diagnostic errors are retained
with signed URLs and authentication headers redacted.
`download_metadata.py` retrieves two mandatory
object catalog JSON members via exact ZIP ranges with frozen member SHA256 and
ZIP CRC checks; this does not mark the 3.74 GB object archive complete.

Runtime availability is per task and per clean/randomized configuration. Clean
`blocks_ranking_rgb`, `blocks_ranking_size`, `handover_block`, `stack_blocks_two`
and `stack_blocks_three` require the complete robot assets plus those two JSON
catalogs. The other 45 clean tasks require the complete objects archive. Every
randomized task also requires the complete background texture archive. Package
imports, GPU access, default robot files, generated cuRobo configuration paths
and official asset completion are checked before admission. These checks do not
claim that every task or seed has been executed.

`finish_install.py --installer-pid PID --output-root DIRECTORY` can accompany an
already running installer without starting another download. It records an
explicit pending state, starts clean native acceptance of all 50 tasks when
objects are verified and extracted, and starts the 50 randomized checks when
backgrounds are ready. It uses the native validation CLI with two actions and
positive physics-step evidence, one worker and a 300-second timeout per task.
Asset waiting has a 12-hour boundary and detects installer exit or PID reuse.
Each configuration has its own log and report; no passed report is written while
assets or acceptance runs are pending. This is a local process, not a scheduler.

The runner invokes native `setup_demo`, `get_obs`, `take_action` with absolute
qpos targets, and `check_success`. Policies are limited to literal `zero` or
uniform joint-range `random` environment checks. Literal zero is rejected for a
robot whose native joint limits exclude it. A run with no actual `scene.step`
raises an error. Physics steps are measured directly, and native success is
reported separately from the unavailable reward. These runs are ineligible for
model comparison and do not constitute policy evaluation or full-horizon
benchmark scores.
