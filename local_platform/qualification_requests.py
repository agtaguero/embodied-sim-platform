"""Transactional request receipts for workstation model qualification."""
from contextlib import contextmanager

from local_platform.native.serde import digest


@contextmanager
def local_qualification_request(models, family, key, parameters):
    """Bind a workstation submission to its registration in the same transaction."""
    if key is None:
        with models.lock:
            yield None, lambda model: model
        return

    key_sha = digest([family, key])
    request_sha = digest(["workstation", family, parameters])
    with models.lock, models.db:
        if not models.db.in_transaction:
            models.db.execute("BEGIN IMMEDIATE")
        row = models.db.execute(
            "SELECT request_sha256,model_id,qualification_round FROM qualification_requests "
            "WHERE key_sha256=?", (key_sha,),
        ).fetchone()
        if row is not None:
            previous = models._get("models", row[1])
            if (row[0] != request_sha or row[2] != previous.get("qualification_round", 1)
                    or previous.get("cluster_model_kind")):
                from fastapi import HTTPException

                raise HTTPException(409, "资格请求的参数或执行配置已改变",
                                    headers={"Idempotency-Status": "terminal"})
        else:
            def remember(model):
                models.db.execute(
                    "INSERT INTO qualification_requests(key_sha256,request_sha256,model_id,qualification_round) "
                    "VALUES(?,?,?,?)", (key_sha, request_sha, model["id"], model.get("qualification_round", 1)),
                )
                return model

            yield None, remember
            return
    # Native ready views check their current evidence without holding the receipt writer.
    yield models._model_view(previous), None
