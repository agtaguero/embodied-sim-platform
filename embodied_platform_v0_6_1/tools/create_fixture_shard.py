from pathlib import Path
import numpy as np
from embodied_contracts.dataset import pack_episode
root=Path(__file__).resolve().parents[1]
metadata=dict(episode_id='episode_fixture_v1',task_release_id='task_mock_a_v1',io_profile_id='io_mock_v1',source_family_id='family_fixture_v1',split='TRAIN')
arrays={'obs__proprio':np.array([[0,0],[.05,1],[.1,1]],dtype=np.float32),'action__command':np.ones((2,1),dtype=np.float32),'rewards':np.array([0.,1.]),'terminated':np.array([False,True]),'truncated':np.array([False,False]),'sim_time_ns':np.array([0,50000000,100000000],dtype=np.int64)}
(root/'fixtures/episode_shard.zip').write_bytes(pack_episode(metadata,arrays))
print('Wrote valid CPU-only trajectory fixture')
