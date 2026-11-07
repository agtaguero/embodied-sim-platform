"""Independent fixed publication, floating-base robot assets and native source identity."""
from __future__ import annotations

import importlib.metadata
from pathlib import Path
import xml.etree.ElementTree as ET

from ..native_ppo.assets import REVISION, SOURCE_RELATIVE, SOURCE_SHA256, _file, _regular
from ..source_replay_assets import validate_asset_references

MODES = {'pd_joint_delta_pos': {'recipe_id': 'maniskill.AnymalC-Reach-v1.anymal_c.ppo.pd_joint_delta_pos.v1',
                        'action_dimension': 12,
                        'checkpoint_name': 'ppo_pd_joint_delta_pos_ckpt.pt',
                        'checkpoint_sha256': 'e679a1ec3aa9cf2eeee8f6b2c233a49fa340480ab614af6b06b6b56393857ba9',
                        'checkpoint_bytes': 1145890,
                        'metadata_name': 'trajectory.none.pd_joint_delta_pos.physx_cuda.json',
                        'metadata_sha256': '64574eb06308b6c19c347b2436e0fcddb5842b21791ee48d29bac366f90eb436',
                        'metadata_bytes': 217688,
                        'metadata_git_blob': '185d187f8239bd154c9b418d02139e7dced94da0',
                        'official_demonstration_commit': 'baab60ede2e89167c1b7aaed41a9aa8e690a9d1e',
                        'controller_class': 'PDJointPosController'}}
NATIVE_SHA256 = {'__init__.py': '35eafdb4f989800edac4909ba8ea5313c917bf9520ddf082db5bc177cf346e74',
 'agents/__init__.py': 'f3b5daf9e68f6db566e8b983d75d75c97481b9191ca131b483fe517646858862',
 'agents/base_agent.py': '64b0c9f45577ef842ae41449af36529e476ad68d26e726de5c9d858496f8824d',
 'agents/controllers/__init__.py': 'b6c776edd5ba6eb4019b9eb709d7541ad14c04d0317bf302a53aaa47957225a6',
 'agents/controllers/base_controller.py': 'a39aa1ec3666ccca4820d0c8c42d3422b266a5a2561c0ca38ab34e42a9d5c249',
 'agents/controllers/pd_joint_pos.py': 'ce05feb05c4370ec2be58c60465082dde15fd97e6398a187a648a5e932a4d58e',
 'agents/multi_agent.py': 'b4523f3af41b52e8574a61392b2c8d97d93f012fed26a13bfd686810623c99e6',
 'agents/registration.py': '853a54bc0b8e38c510c09cc390124835f05c2ea95c8a11c60711469bf0dfdc92',
 'agents/robots/__init__.py': '5f07d5df51a37b92127a44c5dd65f6140422f6e9adb8a6fdfc441e29a843c6e2',
 'agents/robots/anymal/__init__.py': '5c97a28992ef31839b97c713267e3f29610a299e8af7d37a3691c01303536d66',
 'agents/robots/anymal/anymal_c.py': 'a7b0ee2c323bcb1dbf0b5120d955e935300a090ac43c5a68fa5514dab5750cf9',
 'agents/robots/unitree_go/__init__.py': '05a35c81782a5ad43d01152a12a62c933b5a8931ca5e2ff148a7df58bf6ae8bf',
 'agents/robots/unitree_go/unitree_go2.py': '481c02ee18d2a362b1a156b0d0c8bf75557cb88e46b841ee25cbc8eb7f4d2dc7',
 'agents/utils.py': '7af4a3d05787bbc437986086c1698519461c0905c9413945b86fcc6478bf176e',
 'envs/__init__.py': '60f96db4112b4dc7fdbd29e4679e0443cbd300149f145ac1754634024178be68',
 'envs/sapien_env.py': '459196c275764eaf53ccba8e154e3207036399e54c8bdd45f9e7d0919970464b',
 'envs/scene.py': '2e875f4a053fb5687bee3b7858716be3196bd8d6cae35fbf9ad110b031156fed',
 'envs/tasks/__init__.py': '7875c45eadbc63f408002b008993070ca602b8d1e9033d4c9983df3dadb8ecdb',
 'envs/tasks/quadruped/__init__.py': 'fc01d2dc7f428f65d3efefb98f05b534c99559b6714697460cd5ee753e8ead93',
 'envs/tasks/quadruped/quadruped_reach.py': '14efe31beee47bb2c9eb0c28ca5c3c736dfcf03a081df8ab8cf840f4c2caa44f',
 'envs/tasks/quadruped/quadruped_spin.py': 'f6b8a7eb79be92c09e19b64ae8c2c9c36b05b3a5b4731068c4fb65edb834839c',
 'envs/utils/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'envs/utils/observations/__init__.py': '73c1960022b3dd433c8dbb269969f6ad3b5c5c331a62ae696681835b1b9aaab1',
 'envs/utils/observations/observations.py': 'd88a7f15262e0284f3c26cf20f6f994e755ee476160286a857a3f95536a6ac49',
 'envs/utils/randomization/__init__.py': 'ea9f5747dc0d7dde790a7ee5170f38ae78ec2e9dde24969afbddcc617e65fc89',
 'envs/utils/randomization/common.py': '05ee2540bbf93514c7106256849d1f0930c779545f7e07cef3f4c437b73afe7c',
 'envs/utils/randomization/pose.py': 'f4f3e0f90328ac755eddf5787b74fe05162ed04ffc22d718f6b1d657f8e8ea2d',
 'envs/utils/randomization/samplers.py': 'ef75d0bd35420f34caa493125c90d93002a94471d21b746538be9504c4a1f504',
 'render/__init__.py': '532ea1d5bcda9a650ef1054f5420dcb82ba19ee3777b9be8b5a868e3976b006c',
 'render/shaders.py': 'c3d6237b8fb6c83ed9dc2be5b81a98921bb56786107ce9acdf3fd3035b3e79b7',
 'render/version.py': '130d934c2ac8eb4b0bfdc8c4a6bea2b8f1ca28c81332d1685915bf31ebc127fe',
 'sensors/__init__.py': '4d6db09211cddbc747397ba3c620ced88965fc4849744d1ed8c11b819c3b258d',
 'sensors/base_sensor.py': '396b3ae822460c12110e93dd967d93a25e45bc25e007f364d69590afe4367531',
 'sensors/camera.py': 'ebc56b515225a2ecf650160146197c4ee12e2726163a29653ab88466fc09697e',
 'utils/__init__.py': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
 'utils/assets/__init__.py': '81054ac007337089935c0ad296d0562a549452e82e3b5dac6583b7261e4a2eca',
 'utils/assets/data.py': 'fa9d6b35ae4512020281dd75825272d6ace892a2c860b1e24c0d349fc5224b64',
 'utils/building/__init__.py': 'aae088e5660687318b31583f343c98bf61bf33145304bf11e970f86ba898f2a7',
 'utils/building/actor_builder.py': 'd2de84ec1b96294d71e368a4c9c7c9c6302c6073b7a338d1d3624e425bd419f2',
 'utils/building/actors/__init__.py': 'da33a059057fb298087d920a1cf11fe0514ebc121261551a76e9aa5870990cff',
 'utils/building/actors/common.py': '3314dbf270ea34555c009427dd2a0b7fca6296d13972e6af02b186e55971c4d0',
 'utils/building/articulation_builder.py': '2df88ceb8166463407bde0a03112dcfd1a424c4a9b244286fbefb2e61cc24d74',
 'utils/building/ground.py': '61a56df7141fb2a1b41918ca59ed28d5eee974fce637e3cdf0540e77375aae05',
 'utils/building/urdf_loader.py': '4ffd74f5e1d3e955bb562f54968a6177e7f18008fd34dbbfb8dd991c04184552',
 'utils/common.py': '2ae6b0332840befccb166858b7e1b54f701e6b37b32fcaefed1973eb71643aae',
 'utils/geometry/__init__.py': 'd31731f80a9a464b3f6b60fe92544f7ef57d0a34ab8bfb88d59aaf6d37372a0a',
 'utils/geometry/rotation_conversions.py': '1a68afa09de99970954433ef651c5e97e44fd46febb0b2d16c561ad954c77eef',
 'utils/gym_utils.py': '66f56909b8b913014fba394c2348e4948d87855ab6a81a89597bfca61a4ef325',
 'utils/registration.py': '5e553c27ed82de4f8807f42819ac4c4cacc4a4a4ffbee23c3d6b91282d146060',
 'utils/sapien_utils.py': 'c88b239e5e182cd622dce9338c4d73ec72dc744cb2e101e0d97f99b87e21b912',
 'utils/structs/__init__.py': '048b51dd77b4cfac42acc1c011a1f4000015c9ea27b10deaf83254c915226c00',
 'utils/structs/actor.py': 'dacf82803b63928a4317f400adfb7766cb7863d914058acbe226c47c90f28f24',
 'utils/structs/articulation.py': 'fe3fa5782d32f2c1a3674e3b897362c8cc21eea899a583a0a63352cb852743a0',
 'utils/structs/articulation_joint.py': '260d6899bfc35b24ce7b9eceb9dee4790593cdff9c918a7ea263551ab6217ebb',
 'utils/structs/base.py': 'a10eea2dcc544631dacd8add6b4ce241b5210a24227d15b90fc757ef25261593',
 'utils/structs/decorators.py': '2efeb043df3d74e9eb7a8dad07eaa8a439e4781a7f8ec9f5a667d447e398f154',
 'utils/structs/link.py': '1a98bbeb8f6b06d0e8a4e7b08f13a0235e975cd28f08493950f4d32c6c532bcc',
 'utils/structs/pose.py': 'f5578775b35bbd23c8cdcf5384467443a8921ce70120e0495fb06ed5481104f9',
 'utils/structs/render_camera.py': '2b5cacd02212896b0ae4056083d3ff9ead1802560eeb3dcedcddbf3c3e52830c',
 'utils/structs/types.py': '86451c45e986ce7f789e01edecaa9ba6c3f89a08c3960ddb212ca0cf4499e156',
 'utils/wrappers/__init__.py': '41f493c3d44db5012d100cc3d512f1d165e3363212ef054cd882244a42d3e97c',
 'utils/wrappers/flatten.py': 'a85c59d8e3aa59d5de29f73ae82f6ddff2611e8bdf955e3799b11c76783c8cae'}
ROBOT_SHA256 = {'meshes/base.dae': '785bea9b33831f8c741fc0ca070162e73cbf560ea9b03c53abf8978be877fc48',
 'meshes/base.jpg': 'b2fd8e67a836ff57e17bb6c9cea8962641d40b2a6c6d534c15ebd36d07456d4b',
 'meshes/battery.dae': '690077db5140751f38deb1a450ab7c1e92977fc517cd39347758b30da6ca0a84',
 'meshes/battery.jpg': 'dc2968cc934d7259539aa7cacf04d8dba05cce45335c7a17940a56fada1d33be',
 'meshes/bottom_shell.dae': '3a5cfba0c6f632bc3ea816d18a069aefad06698de3f9dea47cc54b6d445a75ac',
 'meshes/bottom_shell.jpg': '03890114260bb60c4e074f64d863939ce8dcb6660c867f5847b45fdbef97c000',
 'meshes/depth_camera.dae': '44876e510ee0c549a85be20ba68ad25dea57322a62983996527a659dbdbaba3c',
 'meshes/depth_camera.jpg': '2d9567d3599fc3fcc2f83a2edbef1831835e816e67d6a91cedfe080e56341453',
 'meshes/drive.dae': '7f8f2e34bed73d0b6ba5b3b0c60850ee2ee6a5e5aa29b8ce30839c1a9ab2b142',
 'meshes/drive.jpg': '2ba492037a1aa86c965725aa184db19f6a4be2791ee204ca099c57ec25dde4d4',
 'meshes/face.dae': '6230397a1618fadc72c7bd5320f5b934048a94259831a53a978ebd03859a046c',
 'meshes/face.jpg': '2ba488643ad18a7332e773f4c68cfd2c9dcbb7ad5da10c49293ff469c4fea3e7',
 'meshes/foot.dae': '145ac1bea2b3c92286cf396251970463f1d67b260b889b1ceaa5be30de0671d2',
 'meshes/foot.jpg': '2ca199d5111e9d72214a026efcf2f4843eff121051f1b8bd660c837032143c3d',
 'meshes/handle.dae': '0ae653321953c54b2d482b7f95e36b7fcf3d92fbadd7c40e02c1656d6e80916e',
 'meshes/handle.jpg': '77f09127642cf642678d13bf73d3fef8fcacb08c3621eff94d8843801da461cb',
 'meshes/hatch.dae': '00ecbf99896b05b191daa622e85a5cfaec98141d199705f61fbe6d61d6675245',
 'meshes/hatch.jpg': '2c94f1942f88dde4041a0dcf7eb7d66c289b0017d37a23df3e3c80631ae7dc5e',
 'meshes/hip.jpg': 'fb7a307df788b2396d769ea2d24d066a83c689932679b78a48c4363b8b525e86',
 'meshes/hip_l.dae': '88ac066c129be6807ccb700a28d5fcf1f9ec4a70c2967ff27dca480972be03d6',
 'meshes/hip_r.dae': 'e862980f2fe4e2de20f4085aede4449c3e58022a18e658828358e5ce821c8e07',
 'meshes/lidar.dae': '633db35d619694d2dfa9f263cf76e1db3a8556c801baeb9298ead365d96947ae',
 'meshes/lidar.jpg': '1a5ae29ab0bfbe1392a03a2713d6b35c0818fc14b51a3ec7ee52948e477348ab',
 'meshes/lidar_cage.dae': '1d0f16f34f36ae844f4935256c0cbe382f532d3b370d4ca2db123b0f0ffb1ce1',
 'meshes/lidar_cage.jpg': '59b58b6dfe7919e93a8a49307c7a731a2722e16a9e4f112801deab6385c07ace',
 'meshes/remote.dae': '0a372ada65117f5f595b97df15fcb6a20d5ac05d101b5ac99335b5ffa228b03a',
 'meshes/remote.jpg': 'ac3fff39a244809b7cd2e61bc264a2500ae0730fd1ab0db2ed7931452cfaf284',
 'meshes/shank.jpg': '1b5f30dcbfef846f23da1b2348cd6d2dd92a9bccc3a3e6a7d7c50e7802d8d7cf',
 'meshes/shank_l.dae': '1c8787d9e055f1330fb7c7cb02a3b780cf4f16b9319c081ebe9cd8d86f5de875',
 'meshes/shank_r.dae': '386f85f0c8572794dac06fdfa439a2f90d803d28263d10002e6417b0f947ffc4',
 'meshes/thigh.dae': 'f2046f66c75689322eef919828b07f02c1ace1838677f78e14e28f2b2343c446',
 'meshes/thigh.jpg': '1fc8e0c0bda1028c6392ad72bb820f1e9744a8068497c4ada51286fc5823efb3',
 'meshes/top_shell.dae': 'd53bc2412da380d7b3ddf11da617880b435e99388a0d19c8db07fdf0b2c756d7',
 'meshes/top_shell.jpg': '3fa585c862a8f9eb3f18b3fcc23ad169869d333939fff57f0f1b12cb1c36bc6c',
 'meshes/wide_angle_camera.dae': 'de0ecd4ff062973990ae232e16f6965a92fb874614b02e982f111bdde8accfb0',
 'meshes/wide_angle_camera.jpg': 'f94a9e342de634ad96c82fd36f02c3f8365ea3fdbeb47d9333b88138cd16f2c1',
 'urdf/anymal.srdf': '95f6ffc6678f09e7a0ab72817931059d5f39d628ec514f159346dc7f92863bbf',
 'urdf/anymal.urdf': 'f5009c6d914510667078afe8f073a217877172fe9ec8355381efe5c16f974e4d'}
SCENE_SHA256 = {'utils/building/assets/grid_texture.png': 'e675a0ae7dcca3428fb026b51fc29160477b376f5ab7b7aa6e966f9e0f0e6575'}
SAPIEN_SHA256 = {'wrapper/urdf_loader.py': '51f41a69cfb9757f057662095c36883c141daae4a50415b8f07bfc5064a5f60a',
 'wrapper/actor_builder.py': '465b64f5430c4d9d98f5a3743746965924283da9d2155271b07ff2674d6b41a1'}


def initialization_dependency_identity(site, *, fresh=False):
    """Bind the installed transforms3d used by native euler2quat initialization."""
    distributions = [dist for dist in importlib.metadata.distributions(path=[str(site)])
                     if dist.metadata.get('Name', '').lower().replace('_', '-') == 'transforms3d']
    if len(distributions) != 1:
        raise ValueError('AnymalC-Reach PPO transforms3d metadata is missing or ambiguous')
    dist = distributions[0]
    metadata = [f for f in dist.files or [] if str(f).endswith('.dist-info/METADATA')]
    if len(metadata) != 1:
        raise ValueError('AnymalC-Reach PPO transforms3d metadata path is ambiguous')
    module = site / 'transforms3d'
    if module.is_symlink() or not module.is_dir() or module.resolve() != module:
        raise ValueError('AnymalC-Reach PPO transforms3d module is missing or linked')
    files = {}
    for path in sorted(module.rglob('*')):
        if '__pycache__' in path.parts or path.suffix in {'.pyc', '.pyo'}:
            continue
        if path.is_symlink():
            raise ValueError('AnymalC-Reach PPO transforms3d contains a symbolic link')
        if path.is_file():
            value = _file(path, module, fresh)
            files[path.relative_to(module).as_posix()] = {k: v for k, v in value.items() if k != 'path'}
    if not {'__init__.py', 'euler.py', 'quaternions.py', '_version.py'} <= files.keys():
        raise ValueError('AnymalC-Reach PPO transforms3d source is incomplete')
    return {'transforms3d': {'version': dist.version, 'module_root': str(module), 'files': files,
        'metadata': _file(Path(dist.locate_file(metadata[0])).absolute(), site, fresh)}}



def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official AnymalC-Reach PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source = _file(runtime / '.runtimes/sources/maniskill-ppo-source/v3.0.1' / SOURCE_RELATIVE, runtime, fresh)
    model_root = runtime / '.models/maniskill-ppo' / REVISION / 'AnymalC-Reach-v1'
    model = _file(model_root / fixed['checkpoint_name'], runtime, fresh)
    metadata = _file(model_root / fixed['metadata_name'], runtime, fresh)
    if (source['sha256'] != SOURCE_SHA256 or model['sha256'] != fixed['checkpoint_sha256']
            or model['size_bytes'] != fixed['checkpoint_bytes']):
        raise ValueError('AnymalC-Reach PPO official source/checkpoint differs from its mode binding')
    if metadata['sha256'] != fixed['metadata_sha256'] or metadata['size_bytes'] != fixed['metadata_bytes']:
        raise ValueError('AnymalC-Reach PPO official metadata differs from its fixed revision')
    native_sources = {name: _file(package / name, package, fresh) for name in NATIVE_SHA256}
    if any(native_sources[name]['sha256'] != expected for name, expected in NATIVE_SHA256.items()):
        raise ValueError('AnymalC-Reach PPO native source differs from official ManiSkill 3.0.1')
    robot = runtime / '.runtimes/assets/maniskill/data/robots/anymal_c'
    robot_assets = {name: _file(robot / name, robot, fresh) for name in ROBOT_SHA256}
    scene_assets = {name: _file(package / name, package, fresh) for name in SCENE_SHA256}
    sapien_root = package.parent / 'sapien'
    loader_sources = {name: _file(sapien_root / name, sapien_root, fresh) for name in SAPIEN_SHA256}
    for actual, expected in ((robot_assets, ROBOT_SHA256), (scene_assets, SCENE_SHA256),
                             (loader_sources, SAPIEN_SHA256)):
        if any(actual[name]['sha256'] != digest for name, digest in expected.items()):
            raise ValueError('AnymalC-Reach PPO robot, scene asset or SAPIEN loader source differs')
    urdf = _regular(robot / 'urdf/anymal.urdf', robot)
    srdf = _regular(robot / 'urdf/anymal.srdf', robot)
    if max(urdf.stat().st_size, srdf.stat().st_size) > 4 * 1024**2:
        raise ValueError('AnymalC-Reach PPO URDF/SRDF exceeds parsing budget')
    try:
        model_xml = ET.parse(urdf)
        ET.parse(srdf)  # Native SAPIEN automatically loads this sibling file.
    except ET.ParseError as exc:
        raise ValueError('AnymalC-Reach PPO URDF/SRDF is invalid') from exc
    joints = [(node.get('name'), node.get('type')) for node in model_xml.iter('joint')
              if node.get('type') != 'fixed']
    if joints != [(leg + '_' + axis, 'revolute') for leg in ('LF', 'RF', 'LH', 'RH')
                  for axis in ('HAA', 'HFE', 'KFE')]:
        raise ValueError('AnymalC-Reach PPO requires the twelve original ANYmalC revolute joints')
    resources = set()
    for node in model_xml.iter():
        ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if ref:
            if any(c in ref for c in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('AnymalC-Reach PPO robot resource URI is invalid')
            resources.add(_regular((urdf.parent / ref).resolve(), robot))
    if {path.relative_to(robot).as_posix() for path in resources} != {
            name for name in ROBOT_SHA256 if name.endswith('.dae')}:
        raise ValueError('AnymalC-Reach PPO robot resource binding is incomplete')
    validate_asset_references(resources, robot)
    for name in SCENE_SHA256:
        path = package / name
        validate_asset_references([path], path.parent)
    gpu = _file(runtime / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', runtime, fresh)
    return {'schema_version': 'maniskill-official-ppo-anymal-reach-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'robot_assets': robot_assets, 'scene_assets': scene_assets, 'robot_asset_root': str(robot),
            'sapien_loader_sources': loader_sources, 'sapien_package_root': str(sapien_root),
            'urdf_path': str(urdf), 'srdf_path': str(srdf), 'physx_gpu_library': gpu, 'robot_uid': 'anymal_c',
            'initialization_dependencies': initialization_dependency_identity(package.parent, fresh=fresh)}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('AnymalC-Reach PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('AnymalC-Reach PPO model, metadata, native source, dependency or scene assets changed')
    return actual
