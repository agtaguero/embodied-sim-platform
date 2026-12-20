"""Real Git events and synthetic two-slot ledgers. No registry, Helm or running site."""

from argparse import Namespace
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.dev import image_promotion as flow, release_inventory as ledger, site_delivery as delivery
from . import test_image_handoff as handoff


batch, site = handoff.batch, handoff.site


def pin(path):
    return sha256(path.read_bytes()).hexdigest()


def command(site, head):
    directory = site.path_state.parent
    path = directory / "isolated-site.json"
    ledger.write(path, {"stateDirectory": str(directory), "formal": {"url": "https://formal.invalid"}})
    return Namespace(site=path, command="resume-updates", expected="r2", expect_main=head,
                     state_sha256=pin(site.path_state), paused_sha256=pin(directory / delivery.MARKER))


@pytest.fixture
def catalog(site, monkeypatch):
    monkeypatch.setattr(ledger, "ROOT", site.repo)
    monkeypatch.setattr(flow, "client", lambda *_: pytest.fail("offline command reached the registry"))
    return ledger.read(site.repo / handoff.offline.updates.CATALOG)


@pytest.mark.parametrize("action", ["rollback", "withdraw"])
def test_no_automatic_replay_after_pause_even_when_the_ledger_stays_identical(site, catalog, action):
    directory = site.path_state.parent
    head = handoff.materials.change(site.repo, handoff.DATA)
    before = handoff.plan(site, head)
    assert before["decision"] == "build"
    receipt = directory / "handoff.json"
    receipt.write_text(json.dumps(before))
    delivery.pause(directory, action, "r3")
    paused = directory / delivery.MARKER
    blocked = pin(paused)
    delivery.pause(directory, action, "r3")
    assert pin(paused) == blocked
    with pytest.raises(ValueError, match="paused"):
        handoff.plan(site, head)
    args = command(site, head)
    flow.run(args, catalog)
    result = handoff.plan(site, head)
    assert result["decision"] == "build" and result["rebuild"] == before["rebuild"]
    assert result["event_id"] != before["event_id"]
    assert result["delivery_epoch"] == pin(paused) != blocked
    with pytest.raises(ValueError, match="stale"):
        handoff.plan(site, head, verify=receipt)
    with pytest.raises(ValueError, match="paused"):
        flow.run(args, catalog)
    delivery.pause(directory, action, "r3")
    assert pin(paused) != blocked
    with pytest.raises(ValueError, match="paused"):
        flow.run(args, catalog)
    doc = handoff.materials.change(site.repo, "docs/only.md")
    with pytest.raises(ValueError, match="paused"):
        handoff.plan(site, doc)


@pytest.mark.parametrize("fault", ["later-main", "ledger", "revision", "journal", "digest",
                                    "copied", "link", "broken", "extra", "duplicate", "directory"])
def test_resume_requires_a_reviewed_head_state_and_pause_without_pending_work(site, catalog, fault):
    directory = site.path_state.parent
    head = handoff.materials.change(site.repo, handoff.DATA)
    delivery.pause(directory, "withdraw", "r3")
    args = command(site, head)
    marker = directory / delivery.MARKER
    if fault == "later-main":
        handoff.materials.change(site.repo, "docs/new.md")
    elif fault == "ledger":
        site.path_state.write_bytes(site.path_state.read_bytes() + b" ")
    elif fault == "revision":
        args.expected = "r5"
    elif fault == "journal":
        (directory / "pending.json").symlink_to("unavailable")
    elif fault == "digest":
        args.paused_sha256 = "1" * 64
    elif fault == "copied":
        ledger.write(marker, dict(ledger.read(marker), site_sha256="1" * 64))
    elif fault == "link":
        marker.symlink_to(marker.rename(directory / "moved"))
    elif fault == "broken":
        marker.write_bytes(b"[]")
    elif fault == "extra":
        ledger.write(marker, dict(ledger.read(marker), extra=True))
    elif fault == "duplicate":
        marker.write_bytes(b'{"action":"resume",' + marker.read_bytes()[1:])
    else:
        marker.rename(directory / "moved")
        marker.mkdir()
    before = marker.read_bytes() if marker.is_file() else None
    with pytest.raises(ValueError):
        flow.run(args, catalog)
    assert (marker.read_bytes() if marker.is_file() else None) == before
    with pytest.raises(ValueError):
        handoff.plan(site, head)


def test_pause_during_review_invalidates_the_event(site, monkeypatch):
    original = handoff.offline.check
    head = handoff.materials.change(site.repo, handoff.DATA)

    def interrupt(*args, **kwargs):
        value = original(*args, **kwargs)
        delivery.pause(site.path_state.parent, "rollback", "r3")
        return value

    monkeypatch.setattr(handoff.offline, "check", interrupt)
    with pytest.raises(ValueError, match="paused"):
        handoff.plan(site, head)


def test_same_directory_lock_holds_when_the_runtime_directory_changes(site, catalog, tmp_path):
    directory = site.path_state.parent
    delivery.pause(directory, "withdraw", "r3")
    args = command(site, site.base)
    other = tmp_path / "xdg"
    other.mkdir()
    code = """from pathlib import Path
import sys
from scripts.dev import site_delivery
try:
    with site_delivery.writer(Path(sys.argv[1])):
        pass
except BlockingIOError:
    sys.exit(23)
"""
    with delivery.writer(directory):
        cmd = [sys.executable, "-B", "-c", code, str(directory)]
        result = subprocess.run(cmd, cwd=Path(__file__).parents[2],
                                env=dict(os.environ, XDG_RUNTIME_DIR=str(other)), timeout=10)
        assert result.returncode == 23
        with pytest.raises(BlockingIOError):
            flow.run(args, catalog)
    assert pin(directory / delivery.MARKER) == args.paused_sha256
    flow.run(args, catalog)
    assert handoff.plan(site, site.base)["decision"] == "noop"
