"""Execute the fixed CPU probes against isolated source, data and static files."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.dev.pilot_image_checks import command, main


@pytest.mark.parametrize("role", ["control", "web", "worker-data"])
def test_exported_argv_does_not_invoke_the_probe(capsys, role, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected local execution"))
    main(["--role", role])
    spec = json.loads(capsys.readouterr().out)
    args = command(role)
    assert spec == dict(role=role, command=args[:1], args=args[1:])
    spec["args"].append("unexpected")
    assert command(role) == args


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("role", ["", "control --help", "web\n", "web; exit 0", "cpu-data", "worker-resource", None, []])
def test_unknown_input_never_becomes_a_command(role):
    with pytest.raises(ValueError):
        command(role)


def check_output(result, role):
    assert result.returncode == 0, result.stderr
    last = result.stdout.splitlines()[-1]
    message = json.loads(last)
    assert last == json.dumps(message, separators=(",", ":"))
    assert set(message) == {"role", "checks"} and message["role"] == role and message["checks"]
    return message["checks"]


def python_probe(tmp_path, role, before=""):
    executable, *args, code = command(role)
    assert executable == "/app/.venv/bin/python" and args == ["-I", "-B", "-c"]
    assert 'sys.path.insert(0, "/app")' in code
    code = code.replace('sys.path.insert(0, "/app")', f"sys.path.insert(0, {str(ROOT)!r})")
    setup = """
import sys, tempfile, types
def offline(event, args):
    if event in {"socket.connect", "socket.bind", "socket.getaddrinfo"}:
        raise RuntimeError("The probe attempted to access a service")
sys.addaudithook(offline)

temporary = tempfile.TemporaryDirectory
def isolated(*, dir):
    if dir != "/tmp":
        raise RuntimeError("Unexpected scratch directory")
    return temporary(dir=".")
tempfile.TemporaryDirectory = isolated
for name in ("mujoco", "gymnasium", "glfw", "OpenGL", "pygame", "sapien", "isaacsim", "torch"):
    sys.modules[name] = None
"""
    if role == "control":
        # The developer environment need not include the object-store client.
        setup += """
def unavailable(*args, **kwargs):
    raise RuntimeError("The check tried to create a live client")
sys.modules["boto3"] = types.SimpleNamespace(client=unavailable)
"""
    else:
        setup += 'sys.modules.update(psycopg=None, boto3=None)\n'
    result = subprocess.run([sys.executable, *args, setup + before + "\n" + code], cwd=tmp_path,
                            env={"PATH": "/usr/bin:/bin", "SIM_PLATFORM_DATA": str(tmp_path / "unused")},
                            capture_output=True, text=True, timeout=30)
    assert not list(tmp_path.iterdir())
    return result


def test_control_checks_the_two_real_entry_points_without_starting_either(tmp_path):
    result = python_probe(tmp_path, "control")
    assert check_output(result, "control") == ["simulation-excluded", "control-entry-points", "postgres-s3-imports"]


@pytest.mark.parametrize("fault", [
    'sys.modules["boto3"] = None',
    'sys.modules["mujoco"] = sys.modules["sys"]',
    'sys.modules["local_platform.app.split_api"] = types.SimpleNamespace(create_api=lambda required: None)',
    'sys.modules["local_platform.app.orchestrator"] = types.SimpleNamespace(main=None)',
])
def test_control_reports_no_result_with_missing_or_unexpected_dependencies(tmp_path, fault):
    result = python_probe(tmp_path, "control", fault)
    assert result.returncode and '"checks"' not in result.stdout


def test_worker_roundtrip_and_rejections_do_not_need_control_packages(tmp_path):
    result = python_probe(tmp_path, "worker-data")
    assert check_output(result, "worker-data") == [
        "dataset-handlers", "episode-roundtrip", "alignment-rejection", "checksum-rejection",
    ]


@pytest.mark.parametrize(("fault", "reason"), [
    ('from local_platform.cluster_pod import handlers\nhandlers.HANDLERS -= {"dataset.import_inspected"}',
     "Missing dataset handlers"),
    ('original_write = data.write_episode\ndata.write_episode = lambda p, n, *a: None if n == "short" else original_write(p, n, *a)',
     "Accepted a short observation sequence"),
    ('data.file_digest = lambda _: "unchanged"', "Accepted a modified episode"),
])
def test_worker_requires_observed_failures(tmp_path, fault, reason):
    setup = f"sys.path.insert(0, {str(ROOT)!r})\nfrom local_platform.data_assets import dataset as data\n"
    result = python_probe(tmp_path, "worker-data", setup + fault)
    assert result.returncode and reason in result.stderr and '"checks"' not in result.stdout


@pytest.mark.parametrize("fault", [None, "nginx", "missing-root", "missing-script", "empty-css", "preload",
                                   "traversal", "source", "link"])
def test_web_uses_nginx_test_mode_and_the_actual_referenced_assets(tmp_path, fault):
    executable, flags, code = command("web")
    assert (executable, flags) == ("/bin/sh", "-ec")
    assert "cd /usr/share/nginx/html" in code
    assets = tmp_path / "assets"
    assets.mkdir()
    js = assets / "index-aB_2.js"
    css = assets / "index-Cd3.css"
    js.write_text("void 0")
    css.write_text("" if fault == "empty-css" else "body{}")
    html = """<script type="module" crossorigin src="/assets/index-aB_2.js"></script>
<link rel="stylesheet" crossorigin href="/assets/index-Cd3.css">
<div id="root"></div>
"""
    if fault == "missing-root":
        html = html.replace('id="root"', 'id="other"')
    elif fault == "missing-script":
        html = html.replace(js.name, "not-built.js")
    elif fault == "source":
        html = html.replace("/assets/" + js.name, "/src/main.tsx")
    elif fault == "traversal":
        html = html.replace(js.name, "../assets/" + js.name)
    elif fault == "link":
        (assets / "linked.js").symlink_to(js)
        html = html.replace(js.name, "linked.js")
    elif fault == "preload":
        html += '<link rel="modulepreload" crossorigin href="/assets/missing.js">\n'
    (tmp_path / "index.html").write_text(html)
    # Check the command and flags without invoking a web server on the test host.
    mock = """nginx() {
    test "$*" = "-t -q -e stderr -c /etc/nginx/nginx.conf"
    test "$1" = "-t"
    return %d
}
""" % (1 if fault == "nginx" else 0)
    code = code.replace("cd /usr/share/nginx/html", "cd .")
    result = subprocess.run([executable, flags, mock + code], cwd=tmp_path, env={"PATH": "/usr/bin:/bin"},
                            capture_output=True, text=True, timeout=5)
    if fault:
        assert result.returncode and not result.stdout
    else:
        assert check_output(result, "web") == ["nginx-config", "vite-entry-assets"]
