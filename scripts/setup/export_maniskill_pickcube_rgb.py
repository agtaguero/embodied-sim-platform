"""Export the deterministic mean actor from ajaykumaar/RL_RobotArm for local visual evaluation."""
import argparse
import hashlib
from pathlib import Path
from typing import Dict

import torch
from torch import nn

CHECKSUM = "4814c38ebee409eeda40e5a919e0081e29e6ff5f981fe989d7687b7a5e635f51"


class PickCubeActor(nn.Module):
    def __init__(self):
        super().__init__()
        layers = []
        for cin, cout, kernel, pool in [(3, 16, 3, 4), (16, 32, 3, 2), (32, 64, 3, 2),
                                        (64, 64, 3, 2), (64, 64, 1, 0)]:
            layers.extend([nn.Conv2d(cin, cout, kernel, padding=kernel // 2), nn.ReLU()])
            if pool:
                layers.append(nn.MaxPool2d(pool))
        self.cnn = nn.Sequential(*layers)
        self.fc = nn.Sequential(nn.Linear(1024, 256), nn.ReLU())
        self.mlp = nn.Sequential(nn.Linear(285, 512), nn.ReLU(), nn.Linear(512, 256), nn.ReLU())
        self.fc_mean = nn.Linear(256, 4)

    def forward(self, obs: Dict[str, torch.Tensor], instruction: str) -> torch.Tensor:
        rgb = obs["rgb/base_camera"].permute(0, 3, 1, 2).float() / 255.0
        image = self.fc(self.cnn(rgb).flatten(1))
        features = torch.cat([image, obs["agent/qpos"], obs["agent/qvel"], obs["extra/is_grasped"].reshape(1, 1),
                              obs["extra/tcp_pose"], obs["extra/goal_pos"]], dim=1)
        return torch.tanh(self.fc_mean(self.mlp(features)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.checkpoint.open("rb") as source:
        if hashlib.sha256(source.read()).hexdigest() != CHECKSUM:
            raise ValueError("Unexpected published checkpoint")
        source.seek(0)
        actor = torch.load(source, map_location="cpu", weights_only=True)["actor"]
    policy = PickCubeActor()
    policy.load_state_dict({key.removeprefix("encoder.encoder."): value for key, value in actor.items()
                            if not key.startswith("fc_logstd.")})
    with args.output.open("xb") as sink:
        torch.jit.save(torch.jit.script(policy.eval()), sink)


if __name__ == "__main__":
    main()
