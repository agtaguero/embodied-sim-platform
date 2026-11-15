"""Repository-owned task parameters; no request-supplied modules or budgets."""
from pathlib import Path
from local_platform.data_assets.dataset import read_json
ROOT = Path(__file__).resolve().parents[3]


def ppo_profile(name):
    return read_json(ROOT / 'config/generation/maniskill-ppo-profiles' / (name + '.json'))
