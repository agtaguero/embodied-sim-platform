from concurrent.futures import ThreadPoolExecutor
import socket
import struct
import threading

import numpy as np
import pytest

from local_platform.native import policy_rpc as rpc


@pytest.mark.parametrize("value", [
    np.arange(120, dtype=np.uint8).reshape(4, 10, 3)[:, ::-1],
    np.array([1.25, -0.125, 1e-12], dtype=">f8"),
    np.array(True), np.array([], dtype=np.float32),
])
def test_numeric_arrays_roundtrip_without_cast_or_layout_changes(value):
    actual = rpc.decode(rpc.encode({"image": value}))["image"]
    assert actual.dtype == value.dtype and actual.shape == value.shape
    assert actual.tobytes() == value.tobytes()


def test_unsafe_or_inconsistent_arrays_are_rejected():
    with pytest.raises(ValueError, match="numeric"):
        rpc.encode(np.array([object()], dtype=object))
    packet = rpc.encode(np.array([1., 2.], dtype=np.float32))
    with pytest.raises(ValueError, match="byte count"):
        rpc.decode({**packet, "shape": [3]})
    with pytest.raises(ValueError, match="dtype or shape"):
        rpc.decode({**packet, "dtype": "O"})
    with pytest.raises(ValueError, match="packet budget"):
        rpc.decode({**packet, "shape": [2**64]})


def test_oversized_header_is_rejected_before_body_read():
    left, right = socket.socketpair()
    with left, right:
        left.sendall(struct.pack("!I", rpc.MAX_PACKET_BYTES + 1))
        with pytest.raises(ValueError, match="packet"):
            rpc.receive(right)


def test_native_methods_preserve_images_actions_and_call_order(tmp_path):
    tmp_path.chmod(0o700)
    endpoint, ready, calls = tmp_path / "p.sock", threading.Event(), []
    pixels = np.arange(360, dtype=np.uint8).reshape(10, 12, 3)
    raw = {"world_vector": np.array([0.1, -0.2, 0.3], dtype=np.float64)}
    action = {"gripper": np.array([-1.], dtype=np.float64)}

    def reset(instruction):
        calls.append(("reset", instruction))

    def step(image, instruction):
        assert image.dtype == np.uint8 and image.tobytes() == pixels.tobytes()
        calls.append(("step", instruction))
        return raw, action

    def visualize(predicted, images, save_path):
        assert predicted[0]["world_vector"].tobytes() == raw["world_vector"].tobytes()
        assert images[0].tobytes() == pixels.tobytes()
        calls.append(("visualize", save_path))

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(rpc.serve, endpoint, "fixed", {
            "reset": reset, "step": step, "visualize_epoch": visualize}, ready=ready.set,
            timeout_seconds=5)
        assert ready.wait(5)
        client = rpc.Client(endpoint, "fixed", timeout_seconds=5)
        try:
            proxy = rpc.NativePolicy(client)
            assert calls == [], "Readiness must not reset, warm up or sample the native policy"
            proxy.reset("place carrot")
            result = proxy.step(pixels, "place carrot")
            assert result[0]["world_vector"].tobytes() == raw["world_vector"].tobytes()
            assert result[1]["gripper"].tobytes() == action["gripper"].tobytes()
            proxy.visualize_epoch([raw], [pixels], tmp_path / "actions.png")
            proxy.reset("next episode")
        finally:
            client.close()
        future.result(timeout=5)
    assert [item[0] for item in calls] == ["reset", "step", "visualize", "reset"]
    assert not endpoint.exists()


def test_native_exception_terminates_stream_and_cannot_replay(tmp_path):
    tmp_path.chmod(0o700)
    endpoint, ready, calls = tmp_path / "p.sock", threading.Event(), []

    def fail():
        calls.append(1)
        raise ArithmeticError("native failure")

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(rpc.serve, endpoint, "fixed", {"step": fail}, ready=ready.set,
                             timeout_seconds=5)
        assert ready.wait(5)
        client = rpc.Client(endpoint, "fixed", timeout_seconds=5)
        with pytest.raises(RuntimeError, match="ArithmeticError: native failure"):
            client.call("step")
        with pytest.raises(OSError):
            client.call("step")
        with pytest.raises(ArithmeticError, match="native failure"):
            future.result(timeout=5)
    assert calls == [1]


def test_wrong_identity_cannot_invoke_native_policy(tmp_path):
    tmp_path.chmod(0o700)
    endpoint, ready, calls = tmp_path / "p.sock", threading.Event(), []
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(rpc.serve, endpoint, "fixed", {"step": lambda: calls.append(1)},
                             ready=ready.set, timeout_seconds=5)
        assert ready.wait(5)
        client = rpc.Client(endpoint, "other", timeout_seconds=5)
        with pytest.raises(EOFError):
            client.call("step")
        with pytest.raises(ValueError, match="frozen stream"):
            future.result(timeout=5)
    assert calls == []
