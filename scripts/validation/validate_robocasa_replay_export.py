"""Export a workbench source replay with the upstream RoboCasa v2.1 converter."""
import argparse
from contextlib import ExitStack
import gzip
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
import xml.etree.ElementTree as ET

import av
import h5py
import numpy as np
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_manifest
from local_platform.generation import software_egl
from local_platform.native.content import file_digest
from local_platform.native.cpu_resources import assigned_cpu_threads
from scripts.validation.resource_pool import diagnostic_lease

CAMERAS = ['robot0_eye_in_hand', 'robot0_agentview_left', 'robot0_agentview_right']


def export_and_verify(dataset, output):
    manifest = read_manifest(dataset)
    metadata, arrays = next(iter_episodes(dataset, manifest))
    execution = manifest['execution']
    software_egl.configure(execution['software_renderer'])
    from lerobot.datasets.lerobot_dataset import LeRobotDataset
    from robocasa.scripts.dataset_scripts import convert_hdf5_lerobot
    from robocasa.utils.lerobot_utils import reorder_hdf5_action
    if version('lerobot') != '0.3.3' or manifest['accepted_episodes'] != 1 or not metadata['quality']['native_success']:
        raise ValueError('Expected pinned RoboCasa converter and one successful workbench episode')
    provenance = metadata['provenance']
    extras = Path(execution['official_source']['directory'])/'data/extras'
    source = extras/provenance['source_episode']
    with gzip.open(source/'model.xml.gz', 'rt') as reader:
        xml = reader.read()
    if hashlib.sha256(xml.encode()).hexdigest() != provenance['source_model_xml_sha256']:
        raise ValueError('Source model XML differs from the recorded scene')
    env_args = json.loads((extras/'dataset_meta.json').read_text())['env_args']
    episode_metadata = source/'ep_meta.json'
    if file_digest(episode_metadata) != provenance['source_episode_metadata_sha256']:
        raise ValueError('Source episode metadata differs from the recorded scene')
    ep_meta = json.loads(episode_metadata.read_text())
    n = metadata['T']
    if env_args['env_name'] != metadata['task_id']:
        raise ValueError('Selected dataset and source environment differ')
    output.mkdir(exist_ok=False)
    hdf5 = output/'demo.hdf5'
    commands = arrays['command__environment_action']
    states = arrays['state__mujoco_flattened'][:-1]
    with h5py.File(hdf5, 'x') as h:
        data = h.create_group('data')
        data.attrs.update(env_args=json.dumps(env_args), total=n)
        ep = data.create_group('demo_0')
        ep.attrs.update(model_file=xml, ep_meta=json.dumps(ep_meta), num_samples=n)
        ep.create_dataset('actions', data=commands)
        ep.create_dataset('states', data=states)
    # The released converter requests 30 image-writer processes. Its frame/codec
    # path also supports a thread-only writer, sized to this invocation's lease.
    with ExitStack() as cleanup:
        original_create = convert_hdf5_lerobot.LerobotDatasetWrapper.create

        def create_dataset(**kwargs):
            kwargs.update(image_writer_processes=0, image_writer_threads=assigned_cpu_threads())
            writer = original_create(**kwargs)
            cleanup.callback(writer.stop_image_writer)
            return writer

        with patch.object(convert_hdf5_lerobot.LerobotDatasetWrapper, 'create', staticmethod(create_dataset)):
            convert_hdf5_lerobot.main(argparse.Namespace(raw_dataset_path=str(hdf5), camera_names=CAMERAS,
                                                        camera_height=256, camera_width=256))
    dest = output/'lerobot'
    info = json.loads((dest/'meta/info.json').read_text())
    modality = json.loads((dest/'meta/modality.json').read_text())
    model_assets = Path(execution['robocasa_source_identity']['robocasa']['source_path'])/'robocasa/models/assets'
    if modality != json.loads((model_assets/'groot_dataset_assets/PandaOmron_modality.json').read_text()):
        raise ValueError('Export modality differs from the official PandaOmron definition')
    readback = LeRobotDataset('local/replay-validation', root=dest, video_backend='pyav')
    if info['codebase_version'] != 'v2.1' or len(readback) != n or readback.num_episodes != 1 or readback.fps != 20:
        raise ValueError('Unexpected upstream dataset version, rate or length')
    parquet, = dest.glob('data/*/*.parquet')
    table = pq.read_table(parquet)
    np.testing.assert_array_equal(np.stack(table['action'].to_pylist()), reorder_hdf5_action(commands, modality))
    side = dest/'extras/episode_000000'
    with np.load(side/'states.npz', allow_pickle=False) as saved:
        np.testing.assert_array_equal(saved['states'], states)
    with gzip.open(side/'model.xml.gz', 'rt') as reader:
        if ET.canonicalize(reader.read(), strip_text=True) != ET.canonicalize(xml, strip_text=True):
            raise ValueError('Converted scene XML differs from the source scene')
    if json.loads((side/'ep_meta.json').read_text()) != ep_meta:
        raise ValueError('Converted episode metadata differs')
    with ExitStack() as stack:
        decoders = {}
        for name in CAMERAS:
            path, = (dest/'videos').glob('*/observation.images.'+name+'/*.mp4')
            decoders[name] = stack.enter_context(av.open(str(path))).decode(video=0)
        for i in range(n):
            item = readback[i]
            if int(item['frame_index']) != i or item['task'] != ep_meta['lang'] or bool(item['next.done']) != (i == n-1):
                raise ValueError(f'Official frame index, instruction or end marker differs at {i}')
            np.testing.assert_allclose(float(item['timestamp']), i/20, atol=1e-5, rtol=0)
            for field in ('action','observation.state','annotation.human.task_name','annotation.human.task_description',
                          'next.reward','next.done'):
                actual = item[field].numpy()
                expected = np.asarray(table[field][i].as_py(), dtype=actual.dtype).reshape(actual.shape)
                np.testing.assert_array_equal(actual, expected)
            for name, decoder in decoders.items():
                actual = (item['observation.images.'+name].numpy()*255).round().astype(np.uint8)
                np.testing.assert_array_equal(actual, next(decoder).to_ndarray(format='rgb24').transpose(2,0,1))
        if any(next(reader, None) is not None for reader in decoders.values()):
            raise ValueError('Unexpected trailing camera frames')
    return dict(dataset_sha256=manifest['sha256'], source_episode=provenance['source_episode'], frames=n,
                format=info['codebase_version'], lerobot_version=version('lerobot'), fps=20, camera_names=CAMERAS,
                decoded_images=3*n, image_writer_processes=0, image_writer_threads=assigned_cpu_threads(),
                parquet_sha256=file_digest(parquet), input_hdf5_sha256=file_digest(hdf5))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('output', type=Path, help='New directory for the source HDF5 and official LeRobot dataset')
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    with diagnostic_lease(args.output.parent/'converter-capacity', 'robocasa-official-export',
                          mode='cpu_shared', cpu_threads=1) as lease:
        os.environ.update(lease.child_environment())
        report = export_and_verify(args.dataset, args.output)
    atomic_json(args.report, report)
