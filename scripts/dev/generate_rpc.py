#!/usr/bin/env python3
"""Generate unchanged wire contracts with the oldest supported ML runtime ABI.

Use .runtimes/protobuf-build with grpcio-tools==1.62.3, grpcio==1.62.3,
protobuf==4.25.8. Generated files work with the official ML protobuf 4.25 and
the control plane's protobuf 7; generating with 7 would break official ML locks.
"""
import importlib.metadata
from pathlib import Path
import subprocess
import sys

ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / ".sim-platform-root").is_file()
    or ((parent / "local_platform").is_dir() and (parent / "scripts").is_dir())
)
if importlib.metadata.version("grpcio-tools") != "1.62.3":
    raise SystemExit("Use the pinned grpcio-tools==1.62.3 build environment")
source = ROOT / "embodied_platform_v0_6_1/contracts"
output = ROOT / "local_platform/rpc"
subprocess.run([sys.executable, "-m", "grpc_tools.protoc", "-I", str(source),
    "--python_out=" + str(output), "--grpc_python_out=" + str(output),
    *[str(source / f"{name}.proto") for name in ("policy", "policy_v2", "simulation")]], check=True)
for name in ("policy", "policy_v2", "simulation"):
    path = output / f"{name}_pb2_grpc.py"
    path.write_text(path.read_text().replace(f"import {name}_pb2 as", f"from . import {name}_pb2 as"))
