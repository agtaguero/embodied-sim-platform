# Independent π0.5 native-reference QA

This QA compares one native reference trajectory with platform run `fb8b1c35d24f472a`. It does not import the platform adapter, runner, policy service, protocol helpers or model registry. It changes no model status or installed runtime. The fixed case is LIBERO-10 task 0, initial state 0, environment/policy seed 42, ten open-gripper warmup steps, 520 scored steps maximum, prediction horizon 10, execution horizon 5.

CPU preparation (does not load a model or initialize CUDA):

```bash
.venv/bin/python -m pytest tests/models/test_pi05_reference_qa.py -q
.venv/bin/python scripts/QA/pi05_reference.py preflight --output /tmp/pi05-qa-preflight.json
```

After the shared GPU coordinator grants an idle window, run exactly one reference case in the LIBERO Python. The output directory must not already exist:

```bash
.runtimes/libero/bin/python -u scripts/QA/pi05_reference.py run --output .local-data/qa/pi05-reference-task0-init0
```

The driver launches the official model in `.runtimes/policy-pi05/bin/python`, using local files only. Compare retained evidence again without CUDA:

```bash
.venv/bin/python scripts/QA/pi05_reference.py compare --reference .local-data/qa/pi05-reference-task0-init0
```

## Frozen native code and boundary adjustments

OpenPI revision is `215abfb217dbac7d5f1273282331b9b1866c0479`; LIBERO revision is `8f1084e3132a39270c3a13ebe37270a43ece2a01`. The original `examples/libero/main.py` SHA-256 is `d53748c95804ada559e3ca867305b8f755d8651c4c7f4e2723ef80aea55a3943`. Whole original AST nodes for `Args`, `eval_libero`, `_get_libero_env` and `_quat2axisangle` are compiled without rewriting. The full official inference source hash list, checkpoint identity, baseline trace and native asset trees are verified. The GPU run additionally hashes every checkpoint file before loading it.

The reference uses native `create_trained_policy(get_config("pi05_libero"), checkpoint)` and `Policy.infer`. No independent reimplementation of the model, normalization, tokenizer or rollout loop is used. Explicit shims are included verbatim in each report:

- Limit the suite to task 0 and one trial. Set native environment horizon 531, preserving the official loop's 520 scored steps plus ten warmup steps.
- Replace websocket transport with bounded, pickle-free local NPZ pipes, retaining the official example's chunk queue and replan interval.
- Set native JAX policy RNG to `jax.random.key(42)` before the first inference; the official default is key 0. There is no extra inference warmup consuming RNG.
- Copy raw camera pixels unchanged and cast native pose/gripper observations to float32 at the transport boundary. Official preprocessing rotates both cameras 180°, uses PIL bilinear `resize_with_pad` to 224, and converts xyzw quaternion to axis-angle. There is no center crop or extra gripper inversion. Before every model call, the policy interpreter independently prepares the same raw observation and requires exact equality with all example-prepared tensors. This also checks the two isolated NumPy/Pillow versions at the actual observation boundary.
- Cast raw model actions to float32 and clip once to [-1,1], matching the declared platform command boundary. All raw predicted chunks and clipped commands are retained; native `env.step` receives float32 scored commands and float64 warmup commands. The official example's `.tolist()` transport would otherwise remove the command dtype.
- Replace video export and progress presentation with trace evidence. This does not add simulation or model steps. LIBERO config, tokenizer cache, logs and traces are output-local; the policy rejects Python internet socket connections and uses the verified local tokenizer through the official cache mechanism.

## Comparison and limits

`reference-actions.jsonl` contains every executed action and resulting native 9D state, reward, done/success, chunk offset, horizons and simulation time. `reference-chunks.jsonl` retains all raw native policy predictions. `reference-summary.json` records script/source/checkpoint identities, shims, environment/policy versions, initial/warmup state hashes and errors. `comparison.json` retains every discrepancy and the first differing step; partial traces are retained on failure.

Comparison uses rtol 0, action atol 1e-6, state atol 1e-8, reward atol 0 and simulation-time atol 1e-9. Discrete fields, initial/warmup hashes, step count and final outcome must match exactly. The report separately states exact numerical equality. A matching success outcome is insufficient. CPU preparation is not GPU parity; one matching case is not a reproduction of published full-suite success rates.

## Observed result, 2026-10-22

The completed independent case **did not pass per-step parity**. The reference succeeded at step 278; baseline `fb8b1c35d24f472a` succeeded at step 256. Their initial-state and post-warmup full MuJoCo-state hashes matched exactly, and there were no reference execution errors. The first action already differed by up to 0.0004576724022626877, exceeding the declared 1e-6 tolerance; the first resulting state differed by up to 2.834537324747583e-6. This single comparison does not establish whether the first difference originates in rendered inputs, GPU numerical behavior, or another boundary. No model READY status was changed.

The concise result and full local artifact hashes are in [evidence/pi05-reference-result.json](evidence/pi05-reference-result.json). All 278 executed steps, 56 raw model chunks and 517 comparison discrepancies remain in `.local-data/qa/pi05-reference-task0-init0/`. CPU checks passed 20 tests; the final CPU preparation evidence is [evidence/pi05-cpu-preflight-final.json](evidence/pi05-cpu-preflight-final.json). The earlier `pi05-cpu-preflight.json` records the initial development snapshot; source hashes in each evidence file identify the exact scripts used at that stage.

Current scripts read runtime specifications from `config/runtime-specs/`. Retained evidence and source snapshots describe their original executions; their recorded hashes are not rewritten for this path update.

A subsequent **fresh first-input capture**, using the same official environment factory, reset and ten warmup steps, exactly matched the fixed validation fixture: both raw RGB images and all three state tensors, plus both prepared 224 RGB images and state8, had identical SHA-256, dtype and shape with zero element differences. Effective robot/controller/camera/rendering parameters matched the platform defaults and explicit arguments. See [evidence/pi05-first-input-capture.json](evidence/pi05-first-input-capture.json). This was a separate EGL-only capture with no model or scored steps. The original full reference did not retain its first raw/prepared input, so this new observation cannot retroactively prove its input identity or establish the cause of the action discrepancy.

Repeat that bounded diagnostic only during an idle GPU window:

```bash
.runtimes/libero/bin/python scripts/QA/pi05_capture_initial_input.py --output .local-data/qa/pi05-reference-input-capture-new
```

## Follow-up diagnosis and final targeted reference

The CPU [platform-versus-official comparison](evidence/pi05-platform-preprocessing.json) executes the platform's unchanged `_prepare_observation` and `_axis_angle` function bodies and captures the unchanged official `eval_libero` loop's first input from a tensor fixture. The fixture probe loads no model or native environment and reports no task score. Both prepared images, state8, float32 axis-angle and prompt match exactly.

The [two-forward native diagnostic](evidence/pi05-native-repeat-forward.json) loads the official policy once and resets its RNG42 before each of two calls on that same fixture. Both complete H10 raw chunks match each other exactly; all 70 float32 command elements also match the platform baseline. They differ from the first historical full-reference chunk. Run this GPU diagnostic only with an explicitly coordinated window:

```bash
.runtimes/policy-pi05/bin/python scripts/QA/pi05_policy_diagnostic.py cpu --output .local-data/qa/pi05-preprocess-new
.runtimes/policy-pi05/bin/python scripts/QA/pi05_policy_diagnostic.py forward --output .local-data/qa/pi05-forward-new
```

One final targeted full reference retained its **actual first raw and prepared inputs before transport**. Both match the frozen fixture and official fixture preprocessing exactly, including dtype and per-tensor SHA. That reference succeeded at step **268**, compared with baseline 256 and historical reference 278. Its first executed command differs from the baseline by at most `0.00020562857389450073`; its full first chunk differs in 42 of 70 elements, with maximum `0.0009153448045253754`. Therefore the declared per-step parity remains **failed** even with exact recorded first-input values. The concrete model-execution/kernel-level cause has not been established. These observations do not justify a generic BF16 explanation or a claim of a platform preprocessing bug.

See [the final concise evidence](evidence/pi05-reference-with-input-result.json). Full inputs/traces/comparisons remain in `.local-data/qa/pi05-reference-task0-init0-with-input/`; earlier failure evidence remains intact. Each completed GPU run also has a `qa-sources/` snapshot so later QA fixes do not obscure the script hashes used for that evidence. No further GPU runs were started.

The QA comparator now checks the exact frozen baseline run name, full result/trace hashes, weights and protocol before numerical comparison. New records separately expose model/manifest/protocol identities; older records retain the mandatory full-result SHA binding, which already includes those fields. Input-capture failures save evidence and return exit code 1 if any raw/prepared/warmup comparison fails. These checks pass 32 CPU tests.
