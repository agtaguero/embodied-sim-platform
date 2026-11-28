"""Carry bounded newline-delimited policy messages on an attempt-private socket."""
import argparse
import os
import socket
import sys


def relay(path, limit):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(str(path))
        with connection.makefile("rb") as responses:
            while line := sys.stdin.buffer.readline(limit + 1):
                if len(line) > limit or not line.endswith(b"\n"):
                    raise ValueError("Incomplete paired policy request")
                connection.sendall(line)
                reply = responses.readline(limit + 1)
                if len(reply) > limit or not reply.endswith(b"\n"):
                    raise ValueError("Incomplete paired policy response")
                sys.stdout.buffer.write(reply)
                sys.stdout.buffer.flush()


def main():
    if sys.argv[1:2] == ["accept"]:
        with socket.socket(fileno=int(sys.argv[2])) as listener:
            connection, _ = listener.accept()
        with connection:
            os.dup2(connection.fileno(), 0)
            os.dup2(connection.fileno(), 1)
        os.execv(sys.argv[3], sys.argv[3:])

    from .processes import await_startup_gate
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket")
    parser.add_argument("limit", type=int)
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--startup-gate-fd", type=int, required=True)
    args = parser.parse_args()
    await_startup_gate(args.startup_gate_fd, args.parent_pid)
    relay(args.socket, args.limit)


if __name__ == "__main__":
    main()
