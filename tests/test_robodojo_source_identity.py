import hashlib

import pytest

from local_platform.robodojo import sources as native


def test_native_source_audit_uses_git_blobs_without_lfs_filters(tmp_path, monkeypatch):
    path = tmp_path / "env/one.py"
    path.parent.mkdir()
    data = b"VALUE = 1\n"
    path.write_bytes(data)
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    calls = []
    def git(source, *args):
        calls.append(args)
        if args[0] == "ls-tree":
            return f"100644 blob {blob}\tenv/one.py\0"
        if args[0] == "ls-files":
            return ""
        raise AssertionError("Audit must never invoke git diff or a content filter")
    monkeypatch.setattr(native, "_git", git)
    result = native._verify_source_files(tmp_path, ".")
    assert result["file_count"] == 1
    assert [args[0] for args in calls] == ["ls-tree", "ls-files"]
    path.write_bytes(b"VALUE = 2\n")
    with pytest.raises(ValueError, match="source bytes differ"):
        native._verify_source_files(tmp_path, ".")


def test_ws_closure_excludes_unrelated_policy_lfs_and_keeps_native_deploy():
    assert native._selected_source("XPolicyLab", "client_server/ws/protocol/client.py")
    assert native._selected_source("XPolicyLab", "policy/Pi_05/deploy.py")
    assert not native._selected_source("XPolicyLab", "policy/OtherPolicy/model.py")
    assert not native._selected_source("XPolicyLab", "policy/Pi_05/openpi/assets/model.safetensors")
    assert native._selected_source("third_party/curobo", "curobo/curobolib/src/kinematics_fused_kernel.cu")
