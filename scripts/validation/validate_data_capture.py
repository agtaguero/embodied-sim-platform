#!/usr/bin/env python3
"""Validate capture with automated external input; this is not hardware evidence."""
from __future__ import annotations

import argparse
from pathlib import Path
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
import numpy as np

from local_platform.generation.capture import CaptureService, code_identity, mount_capture_api
from local_platform.generation.catalog import get_catalog
from local_platform.generation.capture_catalog import get_catalog as capture_catalog
from local_platform.generation.dataset import atomic_json, iter_episodes
from local_platform.generation.portable.task import CONTROL_DT, scene, script_targets
from local_platform.generation.service import GenerationService, now
from local_platform.server import Manager


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if args.data_dir.exists() or args.report.exists():
        raise ValueError("Validation requires new isolated data and report paths")
    args.data_dir.mkdir(parents=True)
    class ValidationManager:
        directory = args.data_dir
        compute_lock = threading.Lock()
        terminate = staticmethod(Manager.terminate)
    manager = ValidationManager()
    generation = GenerationService(manager, lambda: get_catalog({}))
    def admitted_catalog():
        # Offline admission only: generation prerequisites remain enforced.
        items = capture_catalog(generation.catalog())["items"]
        return {"items": [dict(item, available=True) if item.get("capture_backend") == "portable"
                          and item.get("dependencies_available") else item for item in items]}
    capture = CaptureService(manager, generation, catalog=admitted_catalog)
    capture.start()
    app = FastAPI()
    mount_capture_api(app, capture)
    report = {"validation_kind": "automated_external_input_native_capture", "created_at": now(),
              "capture_code_sha256": code_identity(), "hardware_validated": [], "seed": args.seed,
              "passed": False, "accepted_episodes": 0,
              "limitations": ["Keyboard, gamepad and VR hardware are not exercised by this automated protocol test."]}
    try:
        with TestClient(app) as client:
            choices = capture.options()["items"]
            recipe = next(item for item in choices if item["available"] and item["capture_backend"] == "portable")
            report["identity_sha256"] = next(item for item in admitted_catalog()["items"] if item["id"] == recipe["id"])["identity_sha256"]
            response = client.post("/api/capture-sessions", json={"recipe_id": recipe["id"], "device": "external", "seed": args.seed})
            assert response.status_code == 201, response.text
            session = response.json()
            headers = {"X-Capture-Token": session["token"]}
            route = "/api/capture-sessions/" + session["id"]
            start, targets = script_targets(scene(args.seed))
            previous = start
            for index, target in enumerate(targets):
                packet = {"protocol": "local-capture-input.v1", "sequence": index + 1, "deadman": True,
                          "velocity_m_s": ((target - previous) / CONTROL_DT).tolist()}
                response = client.post(route + "/input", json=packet, headers=headers)
                assert response.status_code == 200, response.text
                previous = target
                if index == 0:
                    repeated = client.post(route + "/input", json=packet, headers=headers)
                    assert repeated.json()["steps"] == 1
            response = client.post(route + "/finish", headers=headers)
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["status"] == "saved", result
            manifest = generation.dataset(result["dataset_id"])
            metadata, arrays = next(iter_episodes(generation.dataset_directory(manifest["id"])))
            assert metadata["T"] == 120
            assert arrays["obs__rgb_overview"].shape == (121, 120, 160, 3)
            assert arrays["obs__rgb_overview"].std() > 1
            assert np.linalg.norm(arrays["state__cube_position_m"][-1] - arrays["state__cube_position_m"][0]) > .09
            assert not manager.compute_lock.locked()
            augmentation = next(item for item in generation.catalog()["items"]
                                if item.get("provider") == "portable_mujoco" and item.get("method") == "DEMO_AUGMENT")
            plan = generation.create_plan({"recipe_id": augmentation["id"], "source_dataset_id": manifest["id"]})
            assert plan["status"] == "READY", plan["reasons"]
            report.update(dataset_id=manifest["id"], quality=metadata["quality"], provenance=metadata["provenance"],
                          rgb_shape=list(arrays["obs__rgb_overview"].shape), transitions=metadata["T"],
                          duplicate_input_did_not_repeat_physics=True, compute_released_after_save=True,
                          recipe_id=recipe["id"], dataset_quality_origin=manifest["quality_origin"],
                          source_augmentation_plan_status=plan["status"])
            response = client.post("/api/capture-sessions", json={"recipe_id": recipe["id"]})
            assert response.status_code == 201, response.text
            second = response.json()
            response = client.post("/api/capture-sessions/" + second["id"] + "/cancel", headers={"X-Capture-Token": second["token"]})
            assert response.json()["status"] == "cancelled"
            assert not manager.compute_lock.locked()
            report.update(cancellation_releases_compute=True, passed=True, accepted_episodes=1)
    except BaseException as exc:
        report.update(error_type=type(exc).__name__, error=str(exc)[:2000])
        raise
    finally:
        capture.close()
        atomic_json(args.report, report)
    print(f"capture native validation passed: {args.report}")


if __name__ == "__main__":
    main()
