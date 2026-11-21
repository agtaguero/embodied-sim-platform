# RoboTwin 2.0 native environment checks

The catalog contains all 50 tasks from the pinned official `env_cfg/eval/all_tasks.yml`.
`generate_catalog.py` derives the catalog, native horizons and object requirements
from the official source. `source.json` records the exact RoboTwin, cuRobo and
runtime asset revisions. No demonstration datasets or policy weights are needed.

Use `scripts/setup/setup_robotwin.sh geometry`
for the five clean tasks constructed from geometric primitives, or replace
`geometry` with `assets` to download all objects and background textures.
Installation needs NVIDIA GPU access, a host C++ compiler, Git and the project uv.
Set `ROBOTWIN_CUDA_HOME` to select an existing CUDA toolkit. On Linux x86-64
the installer can also fetch nvcc, CCCL and the CUDA runtime into project tools
using the hashes in [NVIDIA's 12.8.1 release manifest](https://developer.download.nvidia.com/compute/cuda/redist/redistrib_12.8.1.json).
It creates
an independent Python 3.11 environment under `.runtimes/envs/robotwin`, installs the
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
The installer retains completed ZIPs in the upstream checkout's `assets/` directory.
To reuse official ZIPs in another clone, set `SIM_PLATFORM_ROBOTWIN_ARCHIVE_DIR`
to their directory or place them in `.cache/downloads/robotwin/3dc3b798668feb99ac61cc9086d84cbcc3d79186/`.
The installer verifies each archive and can read the two catalog files from a complete local objects ZIP.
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

## Resume the official bilateral Pi05 archive

`scripts/setup/resume_robotwin_pi05.py` recovers the fixed archive after the
previous downloader has stopped. It uses the original aria2 completed-piece
bitmap, preserves the `.aria2` file, and records new segments in
`<archive>.resume.json`. Sparse file size is never download progress. The default
only inspects coverage and hashes completed pieces, apart from a coordination
lock. It does not extract or qualify a model.

```bash
python3 scripts/setup/resume_robotwin_pi05.py /absolute/path/to/archive.tar.gz
python3 scripts/setup/resume_robotwin_pi05.py /absolute/path/to/archive.tar.gz \
  --execute --concurrency 4 --max-seconds 7200 --request-seconds 120 \
  --max-attempts 3 --max-requests 4096 --max-bytes 17179869184
```

The transport requires curl with OpenSSL and verified HTTPS. Each bounded Range
response must have the exact status, range and length; writes are flushed and
read back before the atomic progress record. `--max-requests` counts Range
attempts including retries, each with at most five redirects; the report also
gives an upper bound on HTTP requests. A timeout returns partial progress for a
later explicit invocation. Only the full fixed archive SHA permits
`archive_verified`; it still leaves `model_ready: false`. Do not restart the old
aria2 driver against this archive while the new resume ledger is in use.

## Install the verified archive offline

After the resume process exits with `archive_verified`, use the offline installer:

```bash
python3 scripts/setup/install_robotwin_pi05_archive.py \
  --archive /absolute/path/to/archive.tar.gz \
  --destination /absolute/path/to/pi05-robotwin
# Add --execute after inspecting the preflight result.
```

The installer independently checks the full pinned size/SHA and tar contents; the
presence of an unchanged `.aria2` file does not prevent installation. It holds the
same archive lock as the downloader. It rejects links, special/sparse records,
unsafe or duplicate paths, more than 10000 member headers, and over 64 GiB of
uncompressed content. Execution writes an exclusive private staging directory,
flushes files and directories, then publishes the complete inventory using an
atomic operation that refuses to replace a destination. Existing destinations or
staging directories are never overwritten. Failures report the retained staging
path for inspection; they do not delete cached input. `installed_not_ready` means
only that extraction completed; binding and real model validation follow below.

## Prepare the official bilateral Pi05 binding

`scripts/setup/setup_robotwin_pi05_binding.py` freezes an already completed
official checkpoint installation. It does not download, extract, install packages,
load a model, write READY, or edit the running service's settings. The archive is
pinned to revision `a967b852afa21a9cbf19a198f7e653109042e87c`, 12443100901 bytes,
SHA256 `957b07d4319746c70ed5173c2b0ae11b96872410d139931de603d9b4c974ee1c`.
An unfinished cache is insufficient: the tool requires the completion record
`installation.json` published after verified archive extraction. That record must
use schema `robotwin-pi05-installation.v1`, the exact official `source_url`,
`revision`, `archive_size`, `archive_sha256`, `model_ready: false`,
`validation: "not_run"`, and every extracted file's `path`, `size`, and `sha256`.
The file inventory must cover the entire installed tree, including Orbax metadata,
parameters and the explicitly selected checkpoint normalization asset.

All paths are explicit canonical absolute paths. Preserve the model and native
venv `bin/python` entries; do not replace them with their resolved base interpreters.
The model binary is separately hashed. The frozen OpenPI source specification and
runtime package versions come from `config/runtime-specs/policy-pi05/`; reusing
those inputs does not reuse the LIBERO weights or its model qualification.
Runtime probing reads package metadata in isolated CPU-only Python without ML
imports. The policy binding validator then hashes every recorded checkpoint file.
The selected normalization must provide exactly 14 finite state/action dimensions;
the tokenizer must match the frozen official PaliGemma tokenizer.

First inspect the installed norm candidates; this read-only operation does not
hash model weights or select an asset automatically:

```bash
.venv/bin/python scripts/setup/setup_robotwin_pi05_binding.py \
  --model-root /absolute/path/to/pi05-robotwin --list-assets
```

Then prepare new private files in an existing directory outside the model/source
trees. Substitute an explicitly reviewed asset ID from that checkpoint:

```bash
.venv/bin/python scripts/setup/setup_robotwin_pi05_binding.py \
  --model-root /absolute/path/to/pi05-robotwin \
  --source-root /absolute/path/to/openpi-source \
  --model-python /absolute/path/to/policy-pi05/bin/python \
  --tokenizer-path /absolute/path/to/paligemma_tokenizer.model \
  --asset-id EXPLICIT_INSTALLED_ASSET_ID \
  --native-python /absolute/path/to/robotwin/bin/python \
  --native-source /absolute/path/to/robotwin-source \
  --binding-path /absolute/path/to/private/robotwin-binding.json \
  --settings-fragment-path /absolute/path/to/private/robotwin-settings-fragment.json
```

Both outputs are created exclusively with mode `0600`; existing files are never
overwritten. The settings fragment contains only the `robotwin_execution` block
for a separate configuration review. A successful result is `binding_prepared`,
with real forward and native control still unverified. Missing, incomplete or
drifting inputs return `blocked` with exit code 2 and do not produce a binding.
On 2026-11-02 the original download failed before installation. A bounded OpenSSL
resume was started after transport probes and coverage inspection; the real
binding and subsequent model qualification still require completed installation.
Tiny test fixtures exercise these guards and are not model acceptance evidence.
