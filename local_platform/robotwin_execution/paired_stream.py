"""Relay the locked RoboTwin NDJSON protocol over the Pod's private socket."""
import argparse
import socket
import sys

from local_platform.native.processes import await_startup_gate
from .policy import MAX_PACKET

SOCKET = "/run/sim-pair/control/robotwin.sock"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--startup-gate-fd", type=int, required=True)
    args = parser.parse_args()
    await_startup_gate(args.startup_gate_fd, args.parent_pid)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(SOCKET)
        with connection.makefile("rb") as responses:
            while line := sys.stdin.buffer.readline(MAX_PACKET + 1):
                if len(line) > MAX_PACKET or not line.endswith(b"\n"):
                    raise ValueError("Incomplete RoboTwin request")
                connection.sendall(line)
                reply = responses.readline(MAX_PACKET + 1)
                if len(reply) > MAX_PACKET or not reply.endswith(b"\n"):
                    raise ValueError("Incomplete RoboTwin response")
                sys.stdout.buffer.write(reply)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
