"""Relay the locked RoboTwin NDJSON protocol over the Pod's private socket."""
import argparse
from local_platform.native.paired_stdio import relay

from local_platform.native.processes import await_startup_gate
from .policy import MAX_PACKET

SOCKET = "/run/sim-pair/control/robotwin.sock"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--startup-gate-fd", type=int, required=True)
    args = parser.parse_args()
    await_startup_gate(args.startup_gate_fd, args.parent_pid)
    relay(SOCKET, MAX_PACKET)


if __name__ == "__main__":
    main()
