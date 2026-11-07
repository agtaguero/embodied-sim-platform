# OpenVLA-OFT LIBERO-10 inference runtime

The adapter uses the authors' merged LIBERO-10 checkpoint and local pinned Python
source, without executing checkpoint Python files or loading pickle in inference.

- OFT source: <https://github.com/moojink/openvla-oft>, commit
  `e4287e94541f459edc4feabc4e181f537cd569a8`.
- Authors' Transformers 4.40.1 fork:
  <https://github.com/moojink/transformers-openvla-oft>, commit
  `bc339d9ad707454c0c115970db43c260067c61ab`.
- Model: <https://huggingface.co/moojink/openvla-7b-oft-finetuned-libero-10>,
  revision `95220f9a3421a7ff12d4218e73d09ade830fa9a3`.
- Official setup/evaluator: `LIBERO.md`,
  `experiments/robot/libero/run_libero_eval.py`,
  `experiments/robot/libero/libero_utils.py`,
  `experiments/robot/openvla_utils.py` at that source commit.

Run `bash scripts/setup/setup_oft.sh` from the project. This creates `.runtimes/envs/policy-oft`,
`.runtimes/sources/oft-source`, `.runtimes/sources/oft-transformers-source` and
`.models/oft-libero10`. The inference environment uses the project Python 3.10
base. Restricted conversion uses its own `.runtimes/envs/oft-converter` with
project Python 3.12, CPU Torch 2.7.1, safetensors 0.8.0 and NumPy 1.26.4; NumPy is
explicitly pinned for safetensors tensor conversion. Neither interpreter
borrows LIBERO or IsaacLab packages. `scripts/setup/setup_oft_converter.sh`
tries local wheel/cache inputs with network disabled first, then downloads only
missing packages from official indexes. Installation uses independent copies.
IsaacLab remains separately installed. The old `oft-converter-extra` directory
is historical installation material, no longer a conversion dependency.
Budget about 16 GB for public inference weights, 7 GB for dependencies, plus
download cache. No training dataset, optimizer state or redundant LoRA adapter is
downloaded. When `aria2c` is available, the script uses official HTTPS URLs with
up to two files and eight connections per file, resuming segments under
`.cache/downloads/oft`. Only files whose published LFS SHA256 or Git blob
identity matches are moved into the checkpoint directory. Otherwise the script
uses the Hugging Face HTTPS downloader with Xet disabled. Temporary sparse files
are not reported as completed installation bytes.

Inference uses Torch 2.2.0, bfloat16, no quantization, the authors' Transformers
fork, and CPU TensorFlow 2.15.0 for the reference image pipeline. The source's
current `get_vla` does not force Flash Attention. We use its default attention
selection and record the effective implementation. The local interpreter is
Python 3.10.12; the authors' setup specifies 3.10.14. This is an inference-only
environment, with no claim of reproducing their training environment.
The adapter imports native model modules from the clean pinned checkout while
omitting package initializers that eagerly load RLDS datasets and distributed
training strategies. Model classes, masks, action heads and projectors execute
unchanged from that source; checkpoint-supplied Python is never imported.

The public `.pt` action head and proprio projector are accepted only after their
published LFS size/hash match, loaded with `weights_only=True` on modern Torch,
checked as finite plain tensor dictionaries, stripped of their DDP prefixes,
converted to safetensors, and checked for exact tensor equality. No unrestricted
pickle fallback exists. `safe_components.json` records original and converted
hashes. `installation.json` covers every consumed inference file; checksum
verification does not itself assert that GPU inference has passed.

`Adapter` receives two untouched LIBERO 256×256 RGB camera images, world end
effector position, xyzw quaternion, two gripper joint positions and the task's
instruction. Each image rotates 180°, passes the official JPEG/Lanczos3 resize to
224 and 90% area center crop, then the native Prismatic processor. State is the
8-vector `[position, quaternion_to_axisangle, gripper_qpos]`, normalized using
the checkpoint's `libero_10_no_noops` Q01/Q99 statistics and mask. The native model
returns 8 actions. We apply the official gripper transformation exactly once,
then bound the seven environment commands to [-1,1]. Both prediction and
execution horizon are 8. No network calls are allowed during model load or
prediction. The native reference evaluation uses 10 open-gripper warmup steps
and a 520-step LIBERO-10 policy horizon; this is distinct from random environment
smoke tests.

Local CPU checks on 2026-10-22 passed: all 104 installed distributions are
compatible, native model imports and processor outputs are valid, and both safe
heads have the exact native state-dict keys and shapes with finite values.
`runtime-validation.json` records that check. `preprocessing-validation.json`
records pixel-for-pixel equality for both cameras and exact state equality
against the pinned official function bodies on the real LIBERO fixture; inputs
remain unchanged. These checks do not run the full model or establish readiness.
