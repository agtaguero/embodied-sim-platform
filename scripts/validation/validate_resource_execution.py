#!/usr/bin/env python3
"""Validate real saved-state resource trials in a new isolated output directory."""
from __future__ import annotations

import argparse
import base64
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.resource_execution.service import ResourceExecutionService
from local_platform.resources.service import ResourceService, content, digest, reference
from scripts.validation.resource_pool import diagnostic_pool


def run(directory):
    directory.mkdir(parents=True, exist_ok=False)
    data = directory / "data"
    with (diagnostic_pool(data) as capacity,
          closing(ResourceService(data)) as resources,
          closing(ResourceExecutionService(resources, data, capacity=capacity)) as service):
        created = service.create_template("原生闭环验收")
        sample = service.sample(reference(created["task"]), 7, "保存初态")
        instance = reference(sample["instance"])
        first = service.trial(instance, render=True)
        assert first["status"] == "completed", first["error"]
        assert first["result"]["quality"]["native_success"]
        second = service.trial(instance)
        assert second["status"] == "completed", second["error"]
        assert first["result"]["observations"] == second["result"]["observations"]
        short = service.trial(instance, max_steps=2)
        assert short["status"] == "completed" and not short["result"]["quality"]["native_success"]
        scene = content(created["scene"])
        scene["data"]["randomization"] = []
        scene["data"]["physics"]["friction"] = .65
        for node in scene["data"]["objects"]:
            if node["node_id"] == "cube":
                node["position"] = [.41, .025, .026]
                node["parameters"]["mass_kg"] = .12
            if node["node_id"] == "goal":
                node["position"] = [.58, .025, .025]
        scene = resources.new_version(created["scene"]["resource_id"], created["scene"]["version_id"], scene)
        task = content(created["task"])
        task["data"]["scene"] = reference(scene)
        task = resources.new_version(created["task"]["resource_id"], created["task"]["version_id"], task)
        edited = service.sample(reference(task), 7, "编辑场景后初态")
        edited_trial = service.trial(reference(edited["instance"]), render=True)
        assert edited_trial["status"] == "completed", edited_trial["error"]
        assert edited_trial["result"]["quality"]["native_success"]
        assert first["result"]["provenance"]["model_xml_sha256"] != edited_trial["result"]["provenance"]["model_xml_sha256"]
        assert resources.get(created["scene"]["resource_id"], created["scene"]["version_id"])["data"]["physics"]["friction"] == .55
        image_manifest = {}
        for label, trial in (("original", first), ("edited", edited_trial)):
            images = trial["result"].pop("images")
            for name, encoded in images.items():
                data = base64.b64decode(encoded, validate=True)
                path = directory / f"{label}-{name.replace('_base64', '')}.png"
                path.write_bytes(data)
                image_manifest[path.name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
            (directory / f"{label}-trial.json").write_text(json.dumps(trial, ensure_ascii=False, indent=2))
        assert image_manifest["original-initial_png.png"]["sha256"] != image_manifest["original-final_png.png"]["sha256"]
        summary = {"schema_version": "resource-native-validation.v1", "success": True,
                   "purpose": "configuration_trial", "native_engine": "mujoco",
                   "exact_observation_replay": True, "observations_compared": len(first["result"]["observations"]),
                   "replay_observations_sha256": digest(first["result"]["observations"]),
                   "short_trial_success": short["result"]["quality"]["native_success"],
                   "original_quality": first["result"]["quality"], "edited_quality": edited_trial["result"]["quality"],
                   "native_constraints": sample["native_validation"]["constraints"],
                   "runtime_identity": first["result"]["provenance"]["runtime_identity"],
                   "renderer": first["result"]["provenance"]["render_device"], "images": image_manifest,
                   "limitations": service.templates()["items"][0]["limitations"]}
        (directory / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    result = run(args.output_dir)
    print(json.dumps({key: result[key] for key in ("success", "observations_compared", "renderer", "short_trial_success")}, ensure_ascii=False))
