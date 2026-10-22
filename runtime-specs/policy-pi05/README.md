# Official π0.5 LIBERO runtime

Run `./scripts/setup_pi05.sh` from the project root. It creates an isolated Python
3.11 runtime at `.runtimes/policy-pi05`, pins the official OpenPI checkout at
`.runtimes/openpi-source`, and downloads `.models/pi05-libero`.

`source.json` identifies the exact upstream commit and hashes every OpenPI/client
Python source file plus the official project, lock and LIBERO reference files.
Dependencies use that commit's complete `uv.lock`; no existing environment or
shared Transformers installation is modified. Inference uses native JAX 0.5.3,
Flax 0.10.2 and Orbax 0.11.13, not a third-party converted model.

`checkpoint.json` fixes all 16 official `gs://openpi-assets/checkpoints/pi05_libero`
objects and the public PaliGemma tokenizer by GCS generation, size and CRC32C
(plus MD5 where available). The total download is 12,443,349,504 bytes. Downloads
are resumable `.part` files; only fully verified files receive their final names.
The resulting `installation.json` records local SHA-256 values for every inference
resource. It is installation evidence, not a successful model evaluation.

The LIBERO adapter uses two RGB cameras, 180-degree rotation, official 224×224
resize-with-padding, eef position, quaternion-to-axis-angle and gripper position.
It invokes the official checkpoint normalization and policy, returning ten
7-dimensional actions; the reference executes five before replanning. Gripper
commands are already in LIBERO's convention and are not inverted. Clipping is
equivalent to the native controller's action bounds. JAX's upfront device-memory
preallocation is disabled; 24 GiB compatibility requires actual isolated GPU
verification, not merely package installation. The official reference uses ten
warmup steps and a 520-control-step horizon for LIBERO-10.

Official sources: [OpenPI](https://github.com/Physical-Intelligence/openpi/tree/215abfb217dbac7d5f1273282331b9b1866c0479),
[LIBERO example](https://github.com/Physical-Intelligence/openpi/blob/215abfb217dbac7d5f1273282331b9b1866c0479/examples/libero/main.py).
