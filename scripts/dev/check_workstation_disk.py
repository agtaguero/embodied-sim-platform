"""Check an operator-selected Linux mount before starting storage or backing it up."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID


def check_mount(path, expected_uuid, stop_bytes, warn_bytes, directories=()):
    path = Path(path)
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("Mount path must be absolute and must not contain a symbolic link")
    if not 0 < stop_bytes <= warn_bytes:
        raise ValueError("Require positive ordered stop and warning watermarks")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        result = subprocess.run(
            [
                "findmnt",
                "--kernel",
                "--json",
                "--mountpoint",
                str(path),
                "--output",
                "TARGET,SOURCE,UUID,FSTYPE,FSROOT,MAJ:MIN,OPTIONS",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        (entry,) = json.loads(result.stdout)["filesystems"]
        device = os.fstat(fd).st_dev
        major_minor = f"{os.major(device)}:{os.minor(device)}"
        if (
            entry["target"] != str(path)
            or entry["fsroot"] != "/"
            or UUID(entry["uuid"] or "") != UUID(str(expected_uuid))
            or entry["maj:min"] != major_minor
            or "rw" not in entry["options"].split(",")
        ):
            raise ValueError("Mount identity or write mode differs from the configured volume")
        for directory in map(Path, directories):
            if (
                not directory.is_relative_to(path)
                or directory.resolve(strict=True) != directory
                or not directory.is_dir()
                or directory.stat().st_dev != device
                or not os.access(directory, os.W_OK | os.X_OK, effective_ids=True)
            ):
                raise ValueError(f"Storage directory must be writable on the enrolled volume: {directory}")
        usage = os.fstatvfs(fd)
        available = usage.f_bavail * usage.f_frsize
        if available < stop_bytes:
            raise ValueError(f"Volume has {available} available bytes, below its stop watermark {stop_bytes}")
        return {
            "mount": str(path),
            "source": entry["source"],
            "uuid": entry["uuid"],
            "device": major_minor,
            "filesystem": entry["fstype"],
            "available_bytes": available,
            "total_bytes": usage.f_blocks * usage.f_frsize,
            "below_warning": available < warn_bytes,
        }
    finally:
        os.close(fd)


def physical_disks(source):
    result = subprocess.run(
        ["lsblk", "--inverse", "--noheadings", "--raw", "--output", "TYPE,MAJ:MIN", source],
        check=True,
        capture_output=True,
        text=True,
    )
    return {device for kind, device in (line.split() for line in result.stdout.splitlines()) if kind == "disk"}


def report_observation(credential, observation):
    from local_platform.persistence.postgres import connect

    values = (observation["uuid"], observation["available_bytes"]) if observation else (None, None)
    with connect(credential) as db:
        db.execute("SELECT report_workstation_storage(%s,%s)", values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mount", type=Path, required=True)
    parser.add_argument("--uuid", type=UUID, required=True)
    parser.add_argument("--stop-bytes", type=int, required=True)
    parser.add_argument("--warn-bytes", type=int, required=True)
    parser.add_argument(
        "--directory", type=Path, action="append", default=[], help="Required writable directory on this mount"
    )
    parser.add_argument("--distinct-mount", type=Path)
    parser.add_argument("--distinct-uuid", type=UUID)
    parser.add_argument("--distinct-stop-bytes", type=int, help="Backup stop threshold, paired with --distinct-warn-bytes")
    parser.add_argument("--distinct-warn-bytes", type=int, help="Backup warning threshold, paired with --distinct-stop-bytes")
    parser.add_argument("--distinct-directory", type=Path, action="append", default=[],
                        help="Required writable directory on the backup mount")
    parser.add_argument("--report-to", type=Path, help="Database credential of the enrolled storage monitor")
    args = parser.parse_args()
    if bool(args.distinct_mount) != bool(args.distinct_uuid):
        parser.error("Use both --distinct-mount and --distinct-uuid for an independent backup volume")
    if (args.distinct_stop_bytes is None) != (args.distinct_warn_bytes is None):
        parser.error("Specify both --distinct-stop-bytes and --distinct-warn-bytes")
    if not args.distinct_mount and (args.distinct_directory or args.distinct_stop_bytes is not None):
        parser.error("Backup directories or thresholds require --distinct-mount and --distinct-uuid")
    try:
        current = check_mount(args.mount, args.uuid, args.stop_bytes, args.warn_bytes, args.directory)
        if args.distinct_mount:
            other = check_mount(
                args.distinct_mount, args.distinct_uuid,
                args.stop_bytes if args.distinct_stop_bytes is None else args.distinct_stop_bytes,
                args.warn_bytes if args.distinct_warn_bytes is None else args.distinct_warn_bytes,
                args.distinct_directory,
            )
            disks = physical_disks(current["source"])
            other_disks = physical_disks(other["source"])
            if not disks or not other_disks or not disks.isdisjoint(other_disks):
                raise ValueError("The source and backup must resolve to independent physical disks")
            current["distinct_volume"] = other
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        current = None
        print(f"Storage preflight failed for {args.mount}: {error}", file=sys.stderr)
    if args.report_to:
        try:
            report_observation(args.report_to, current)
        except Exception as error:
            print(f"Storage observation could not reach its database ({type(error).__name__})", file=sys.stderr)
            return 1
    if current is None:
        return 1
    print(json.dumps(current, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
