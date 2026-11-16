"""Versioned checkpoint declarations, separate from inference or score qualification.

Only dedicated, fixed-checkpoint registries call this module. These declarations
are not evidence that training was reproduced. Frozen v1 declarations must remain
stable; changed declarations require a new schema, never rewriting old records.
"""


def training_provenance(benchmark):
    if benchmark == "robotwin":
        checkpoint = {
            "repository": "https://huggingface.co/datasets/TianxingChen/RoboTwin2.0",
            "revision": "a967b852afa21a9cbf19a198f7e653109042e87c",
            "path": "cotrain_ckpt/Pi_05/RoboTwin-lerobot_v30-aloha_agilex-joint-0.tar.gz",
        }
        track, source = "cotrain_unspecified", "official_public_cotrain_checkpoint"
    elif benchmark == "robocasa":
        checkpoint = {
            "repository": "https://huggingface.co/robocasa/robocasa365_checkpoints",
            "revision": "c484448aba1a9b60a04c9b0ca117241518ea69f3",
            "path": "pi05_pretrain_human300/multitask_learning/75000",
        }
        track, source = "multitask_pretraining", "official_public_multitask_pretrain_checkpoint"
    else:
        raise ValueError("Unknown fixed-checkpoint benchmark")
    return {"schema": "native-training-provenance.v1", "scope": "registry_checkpoint_declaration",
            "checkpoint": checkpoint, "source": source, "track": track,
            "status": "checkpoint_declared_training_not_independently_verified",
            "task_group": None, "data_fraction": None, "local_finetuning": False}
