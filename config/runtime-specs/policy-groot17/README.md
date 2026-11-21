# GR00T N1.7 / LIBERO-10 policy runtime

This is an isolated **inference** runtime. It uses the unmodified official
NVIDIA source at `dac54b313160c201c450f97df0fd74ebd379c892` and the official
`nvidia/GR00T-N1.7-LIBERO` checkpoint at
`94a57dda8a41d792233ef415459864719d10691d`, subfolder `libero_10`.

```sh
bash scripts/setup/setup_groot17.sh --environment-only
bash scripts/setup/setup_groot17.sh --assets-only
# After the user has obtained Cosmos access and logged in using hf auth login:
bash scripts/setup/setup_groot17.sh --cosmos
```

`--all` installs the environment and public assets; it does not accept model
terms or request access. `--cosmos` uses the existing user login, checks actual
file access, then downloads the backbone. It returns exit code 2 when access
is unavailable. Tokens are neither copied nor printed. The user-facing access
page is <https://huggingface.co/nvidia/Cosmos-Reason2-2B>.

Paths relative to the project root:

- Python: `.runtimes/envs/policy-groot17/bin/python`
- Official source: `.runtimes/sources/groot17-source`
- Checkpoint: `.models/groot17-libero10/libero_10`
- Backbone cache: `checkpoint/dependencies/huggingface` (owned regular files)
- Download staging: `.cache/downloads/groot17` and
  `.cache/downloads/groot17-cosmos/<revision>`
- Installation artifact: `checkpoint/installation.json` (SHA256 and size for
  every inference file, plus exact dependency revision and hashes when present)

Only the seven inference files listed in `source.json` are selected. The main
tensor payload is 6,910,361,856 bytes; the much larger training-state folders
are excluded. Public tensor downloads use at most 16 official HTTPS connections
when aria2 is available; each file moves from staging only after its upstream
LFS SHA256 matches. The gated Cosmos dependency is pinned to
`9ce19a195e423419c349abfc86fd07178b230561` and its inference files total
4,888,970,298 bytes. `requirements.in` is the inference import subset of NVIDIA's
`pyproject.toml`; training/ONNX/TensorRT packages are omitted. The exact official
builds are `torch==2.9.0+cu128` and `torchvision==0.24.0+cu128`. Flash Attention
uses NVIDIA's documented upstream 2.8.3 wheel for Python 3.12 and torch 2.9.
`prepare_environment.py` obtains these three wheels from the pinned official
`uv.lock`, verifies every full-file SHA256, and can reuse verified wheels in
`.cache/wheels/groot17`, with incomplete wheel downloads under
`.cache/downloads/groot17-wheels` when using aria2. The standard-library downloader
resumes a partial file in the wheelhouse when aria2 is unavailable. Both read the
committed URL, digest and byte length from `pinned-wheels.json`. The
resolved installed package list is recorded separately. The final import check
requires the full CUDA build versions above and does not load a model or allocate
a GPU context.

The adapter sets `HF_HUB_OFFLINE=1` and uses `HUGGINGFACE_HUB_CACHE`, leaving
`HF_HOME` and the user's token location unchanged. Inference performs no
download. Missing gated assets are an explicit installation failure and never
select a random policy or another model.

On repeat installation, the setup command checks the 18 installed inference files
against the released inventory and hashes their contents before contacting the Hub.
A complete installation can therefore be verified offline. Downloading missing
Cosmos files still requires the operator's authorized Hub account.

The environment supplies raw RGB cameras. The adapter rotates both cameras by
180 degrees, converts xyzw quaternion to axis-angle, and supplies the official
`LIBERO_PANDA` modality layout. Native checkpoint processing handles its own
crop/resize and state/action normalization. Its visible output horizon is read
from the processor (16 for this checkpoint), while the model's padded internal
horizon is 40; execution uses eight actions before replanning. The final
gripper command is `-sign(2*x-1)` exactly once, matching the official LIBERO
wrapper. Normalized control components are clipped to the native controller's
[-1, 1] bounds.

The platform's shared 520-step / fixed-initial-state evaluation is a distinct
protocol from NVIDIA's published example (720 steps and its own reset flow).
Do not claim that a platform run reproduces the published success rate.

References:

- <https://github.com/NVIDIA/Isaac-GR00T>
- <https://github.com/NVIDIA/Isaac-GR00T/blob/dac54b313160c201c450f97df0fd74ebd379c892/examples/LIBERO/README.md>
- <https://github.com/NVIDIA/Isaac-GR00T/blob/dac54b313160c201c450f97df0fd74ebd379c892/gr00t/eval/sim/LIBERO/libero_env.py>
- <https://huggingface.co/nvidia/GR00T-N1.7-LIBERO>

The repository code is Apache-2.0. The model card specifies NVIDIA Open Model
License Agreement for the model; preserve this distinction and the Cosmos
dependency's own terms rather than inferring a model license from the code.
