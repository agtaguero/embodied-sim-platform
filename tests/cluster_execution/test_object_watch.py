"""Namespaced list/watch transport and reconciliation hints, using a simulated Kubernetes API."""

import json
import threading

import httpx

from local_platform.cluster_execution.kubernetes import KubernetesClient
from local_platform.cluster_execution.watch import ATTEMPT_LABEL, ObjectWatch


def item(uid, rv, attempt):
    return {"metadata": {"uid": uid, "resourceVersion": rv, "labels": {ATTEMPT_LABEL: attempt}}}


def test_expired_watch_relists_both_changed_and_missing_uids():
    calls = []
    relisted = threading.Event()
    second = item("second", "11", "original-attempt")

    def respond(request):
        params = dict(request.url.params)
        calls.append(params)
        assert request.url.path == "/apis/batch/v1/namespaces/trial/jobs"
        assert params["labelSelector"] == ATTEMPT_LABEL
        if params.get("watch"):
            if params["resourceVersion"] == "12":
                relisted.set()
                return httpx.Response(410)
            assert params["resourceVersion"] == "10"
            events = [
                {"type": "MODIFIED", "object": second},
                {"type": "MODIFIED", "object": second},
                {"type": "BOOKMARK", "object": {"metadata": {"resourceVersion": "11"}}},
                {"type": "ERROR", "object": {"kind": "Status", "code": 410, "reason": "Expired"}},
            ]
            return httpx.Response(200, content="\n".join(map(json.dumps, events)))
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={"items": [item("first", "8", "gone")], "metadata": {"resourceVersion": "10", "continue": "next"}},
            )
        if params.get("continue"):
            return httpx.Response(
                200, json={"items": [item("second", "9", "original-attempt")], "metadata": {"resourceVersion": "10"}}
            )
        return httpx.Response(200, json={"items": [second], "metadata": {"resourceVersion": "12"}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = KubernetesClient("https://kube.example", "trial", client=http)
        watch = ObjectWatch(client)
        runner = threading.Thread(target=watch._run, args=("jobs",))
        runner.start()
        try:
            assert relisted.wait(4)
        finally:
            watch.stop.set()
            runner.join(4)
        assert watch.relists["jobs"] == 2 and watch.disconnects["jobs"] >= 1
        assert watch.seen["jobs"] == {"second": ("11", "original-attempt")}
        assert watch.drain() == ({"gone", "original-attempt"}, True)
        assert watch.drain() == (set(), False)


def test_normal_watch_end_resumes_from_snapshot_and_then_bookmark():
    calls = []

    def respond(request):
        cursor = request.url.params.get("resourceVersion")
        calls.append(cursor)
        if cursor is None:
            return httpx.Response(200, json={"items": [], "metadata": {"resourceVersion": "opaque-start"}})
        if len(calls) == 2:
            return httpx.Response(200, content=b"")
        if len(calls) == 3:
            bookmark = {"type": "BOOKMARK", "object": {"metadata": {"resourceVersion": "opaque-next"}}}
            return httpx.Response(200, content=json.dumps(bookmark))
        watch.stop.set()
        return httpx.Response(200, content=b"")

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        watch = ObjectWatch(KubernetesClient("https://kube.example", "trial", client=http))
        watch._run("jobs")
    assert calls == [None, "opaque-start", "opaque-start", "opaque-next"]
    assert watch.disconnects["jobs"] == 0 and watch.relists["jobs"] == 1


def test_watch_overflow_requests_complete_reconciliation():
    watch = ObjectWatch(None, limit=1)
    watch.observe("pods", {"type": "ADDED", "object": item("pod-a", "7", "work-a")})
    watch.observe("pods", {"type": "ADDED", "object": item("pod-b", "9", "work-b")})
    assert watch.drain() == ({"work-a"}, True)
    assert len(watch.seen["pods"]) == 1
