"""Registered model and upstream checkpoint identities for the serial protocols."""

# These fixed namespaces also identify the two historical run formats.
SERIAL_CHECKPOINTS = {
    "robotwin_serial": "official-robotwin-pi05-step29999",
    "robocasa_serial": "official-robocasa-pi05-pretrain-75000",
}


def serial_identity(namespace, preflight):
    if namespace not in SERIAL_CHECKPOINTS or not preflight.get("model_id"):
        return {}
    model_id = preflight["model_id"]
    return {"model_id": model_id, "model_ids": [model_id], "checkpoint_id": SERIAL_CHECKPOINTS[namespace]}
