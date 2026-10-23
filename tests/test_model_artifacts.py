import base64
import hashlib

import numpy as np
from fastapi.testclient import TestClient
from safetensors.numpy import save

from local_platform.server import create_app


def test_validated_weight_export_rejects_changed_files_and_unlisted_paths(tmp_path):
    weights = save({"W": np.zeros((1, 4), dtype=np.float32), "b": np.zeros(1, dtype=np.float32)})
    with TestClient(create_app(tmp_path)) as client:
        # Historical baseline artifacts remain downloadable after creation is retired.
        model = client.app.state.manager.models.register("Historical export regression", weights)
        assert model["status"] == "READY"
        prefix = f"/api/models/{model['id']}/artifacts/"
        downloaded = client.get(prefix + "weights.safetensors")
        assert downloaded.content == weights
        assert hashlib.sha256(downloaded.content).hexdigest() == model["weights_sha256"]
        assert client.get(prefix + "manifest.json").json()["id"] == model["id"]
        assert client.get(prefix + "validation.json").json()["valid"] is True
        assert client.get(prefix + "private.json").status_code == 404
        folder = tmp_path / "models" / model["id"]
        (folder / "weights.safetensors").write_bytes(b"altered")
        assert client.get(prefix + "weights.safetensors").status_code == 409
        (folder / "validation.json").unlink()
        (folder / "validation.json").symlink_to(tmp_path / "models.sqlite3")
        assert client.get(prefix + "validation.json").status_code == 404


def test_rejected_model_cannot_export_or_evaluate(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        model = client.app.state.manager.models.register("Historical malformed", b"not weights")
        assert model["status"] == "REJECTED"
        assert client.get(f"/api/models/{model['id']}/artifacts/weights.safetensors").status_code == 404
        # The registry enforces this before any policy process can load weights.
        import pytest
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as error:
            client.app.state.manager.models.evaluation_binding(model["id"])
        assert error.value.status_code == 409
