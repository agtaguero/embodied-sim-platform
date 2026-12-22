"""Stage, qualify and promote project images, or inspect the accepted release inventory."""

import argparse
import json
from pathlib import Path
import sys

if __package__:
    from . import image_promotion, release_compose, release_helm, release_inventory, release_workloads
    from .release_host import sync_host
    from .release_registry import Registry, split_ref
else:
    import image_promotion
    import release_compose
    import release_helm
    import release_inventory
    import release_workloads
    from release_host import sync_host
    from release_registry import Registry, split_ref


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("catalog", help="List planned roles and their Dockerfile or upstream source")
    show = commands.add_parser("show", help="Show current and rollback image identities")
    show.add_argument("state", type=Path)
    bootstrap = commands.add_parser("bootstrap", help="Read the enrolled service's offline recovery inputs")
    bootstrap.add_argument("state", type=Path, help="Accepted releases.json beside its Helm snapshots")
    bootstrap.add_argument("--consumer", required=True, help="primary or a registered cluster/namespace/release")
    bootstrap.add_argument("--slot", choices=("current", "rollback"), default="current")
    bootstrap.add_argument("--format", choices=("values", "manifest", "bindings"), default="values")
    workload = commands.add_parser("workload-bindings", help="Read the accepted image pins of one Kubernetes workload")
    workload.add_argument("--site", required=True, type=Path)
    workload.add_argument("--slot", choices=("current", "rollback"), default="current")
    workload.add_argument("workload", help="Registered cluster/namespace/kind/name")
    service = commands.add_parser("host-service", help="Start or supervise a registered Compose recovery input")
    service.add_argument("--site", required=True, type=Path)
    service.add_argument("--consumer", required=True, help="Registered docker/project/service")
    service.add_argument("action", choices=("check", "start", "watch", "stop"))
    service.add_argument("--receipt", type=Path, help="Per-unit supervisor record used by watch and stop")
    host = commands.add_parser("host", help="Reconcile this Docker host with a verified release")
    host.add_argument("state", type=Path)
    host.add_argument("--authority", required=True)
    host.add_argument("--previous-authority")
    host.add_argument("--registry")
    host.add_argument("--credentials", type=Path)
    host.add_argument("--in-use", type=Path)
    host.add_argument("--completed-build", action="append", type=Path, default=[])
    host.add_argument("--apply", action="store_true")
    image_promotion.configure(commands)
    args = parser.parse_args()
    inv = release_inventory
    catalog = inv.read(inv.CATALOG)
    if args.command == "catalog":
        for role, row in catalog.items():
            print(role, row.get("upstream") or row["dockerfile"], row.get("target") or row.get("version", ""),
                  row.get("digest", ""), sep="\t")
    elif args.command == "host-service":
        site = inv.read(args.site)
        target = release_workloads.targets(site).get(args.consumer)
        if not target or target["kind"] != "ComposeService":
            parser.error("Choose an enrolled Compose consumer")
        if (args.action in {"watch", "stop"}) != (args.receipt is not None):
            parser.error("Supply --receipt for watch and stop")
        if args.action == "watch":
            sys.exit(release_compose.watch(site, target, args.receipt))
        elif args.action == "stop":
            release_compose.stop_watched(target, args.receipt)
        else:
            if args.action == "start":
                image, cid = release_compose.start(site, target)
            else:
                with release_compose.service_lock(target):
                    image, cid = release_compose.current(site, target)
            print(json.dumps({"image": image, "id": cid}))
    elif args.command == "workload-bindings":
        site = inv.read(args.site)
        directory = Path(site["stateDirectory"])
        state = inv.read(directory / "releases.json")
        inv.validate(state, catalog)
        release = state[args.slot]
        if release is None:
            parser.error(f"No {args.slot} release is enrolled")
        try:
            bindings = release_workloads.bootstrap(site, directory, release, args.workload)
        except (KeyError, ValueError, FileNotFoundError) as exc:
            parser.error(f"Cannot read {args.workload} at {release['revision']}: {exc}")
        print(json.dumps(bindings, indent=2, sort_keys=True))
    elif args.command in {"show", "host", "bootstrap"}:
        state = inv.read(args.state)
        inv.validate(state, catalog)
        if args.command == "bootstrap":
            if not state.get(args.slot):
                parser.error(f"No {args.slot} release is enrolled")
            revision = state[args.slot]["revision"]
            try:
                values, manifest = release_helm.bootstrap(args.state.parent, state[args.slot], args.consumer)
            except (KeyError, ValueError, FileNotFoundError) as exc:
                parser.error(f"Cannot read {args.consumer} at {revision}: {exc}")
            if args.format == "manifest":
                sys.stdout.write(manifest)
            else:
                data = values if args.format == "values" else image_promotion.image_bindings(values)
                print(json.dumps(data, indent=2, sort_keys=True))
        elif args.command == "show":
            for slot, release in state.items():
                if release:
                    for key, row in sorted(release["images"].items()):
                        role, _ = inv.image_key(key, catalog)
                        recipe = catalog[role]
                        base = recipe.get("upstream") or recipe["dockerfile"] + (
                            "#" + recipe["target"] if recipe.get("target") else "")
                        print(slot, release["revision"], inv.NAMESPACE + "/" + role + ":" + row["tag"],
                              split_ref(row["source"])[1], row.get("recipe", base), sep="\t")
        else:
            holds = inv.read_holds(args.in_use) or set()
            with inv.lock("docker-host/" + inv.NAMESPACE):
                sync_host(state, args.authority, [inv.read(p) for p in args.completed_build], {d for _, d in holds},
                          args.apply, catalog, inv.RELEASE_TAG, Registry(args.registry, args.credentials) if args.registry else None,
                          previous_authority=args.previous_authority)
    else:
        try:
            image_promotion.run(args, catalog)
        except image_promotion.PostCommitCleanupError as exc:
            print(json.dumps(exc.report), file=sys.stderr)
            raise SystemExit(3) from None


if __name__ == "__main__":
    main()
