#!/usr/bin/env python3
"""Read back LIBERO source, initial state, action, timing and software-renderer facts."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def audit(directory):
    import h5py
    import numpy as np
    from local_platform.data_assets.dataset import iter_episodes, read_manifest
    from local_platform.generation.libero_software_renderer import is_mesa_llvmpipe
    from scripts.validation.validate_source_replay import audit as source_audit

    result = source_audit(directory)  # Full source SHA, original command dtype/values and family/split.
    manifest = read_manifest(directory)
    fixed = manifest['execution']['official_source']
    if fixed['source']['benchmark_id'] != 'libero' or manifest['split'] != 'TRAIN':
        raise ValueError('Registry validation requires LIBERO TRAIN source replay')
    errors, renderers, frames = [], set(), 0
    with h5py.File(Path(fixed['directory'])/'trajectory.h5', 'r') as source:
        for metadata, arrays in iter_episodes(directory, manifest):
            provenance = metadata['provenance']
            group = source['data'][provenance['source_episode']]
            error = float(np.max(np.abs(arrays['state__mujoco_flattened'][0]-group['states'][0])))
            if not error < 1e-10:
                raise ValueError('Published initial state differs from original source')
            errors.append(error)
            model = group.attrs['model_file']
            if isinstance(model, bytes):
                model = model.decode()
            if (provenance['source_model_xml_sha256'] != hashlib.sha256(model.encode()).hexdigest() or
                    provenance.get('state_forcing_after_initialization') is not False or
                    provenance.get('scene_augmentation') is not False):
                raise ValueError('Source model or initialization semantics differ')
            steps = metadata['T']
            if not np.array_equal(arrays['sim_time_ns'], np.arange(steps+1, dtype=np.int64)*50_000_000):
                raise ValueError('LIBERO replay does not retain actual 20 Hz simulation timestamps')
            if metadata['quality'].get('native_success') is not True or metadata['quality'].get('initial_state_success') is not False:
                raise ValueError('Complete current-native success record is missing')
            rgb = []
            for name, value in arrays.items():
                if name.startswith(('obs__', 'state__')) and len(value) != steps+1:
                    raise ValueError('Incomplete LIBERO state/observation frames')
                if name.startswith('obs__rgb_'):
                    if value.dtype != np.uint8 or value.shape != (steps+1,128,128,3) or not np.ptp(value[0]) or np.array_equal(value[0],value[-1]):
                        raise ValueError('LIBERO RGB output is missing, constant or malformed')
                    rgb.append(name); frames += len(value)
            if len(rgb) != 2:
                raise ValueError('LIBERO replay requires both source-compatible RGB camera views')
            rendering = provenance['rendering']
            if (rendering.get('cuda_device_count') != 0 or
                    not is_mesa_llvmpipe(rendering.get('vendor'), rendering.get('renderer')) or
                    'EGL_MESA_device_software' not in rendering.get('device_extensions','').split()):
                raise ValueError('Replay used a renderer outside the frozen software binding')
            renderers.add(rendering['renderer'])
    result.update(schema_version='generation-libero-source-audit.v1',
                  initial_state_max_abs_error=max(errors), source_model_xml='passed',
                  simulation_timing='20 Hz actual timestamps', rgb_observation_samples=frames,
                  actual_renderers=sorted(renderers), cuda_device_count=0,
                  scope='Published arrays/provenance readback; native success was evaluated by the executor, not re-simulated by this audit.')
    return result


def main():
    from local_platform.data_assets.dataset import atomic_json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset_directory',type=Path)
    parser.add_argument('--report',type=Path,required=True)
    args = parser.parse_args()
    atomic_json(args.report,audit(args.dataset_directory))


if __name__ == '__main__':
    main()
