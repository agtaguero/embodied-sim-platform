"""The platform release version; `config/version.json` is the single source."""
import json
from pathlib import Path

VERSION = json.loads((Path(__file__).resolve().parents[1] / "config/version.json").read_text())["version"]
