"""Verify ordered catalog additions and save a portable list of pins. No package or image payloads are opened."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

if __package__:
    from . import check_offline_build as offline
else:
    import check_offline_build as offline


def encode(checksum, extensions):
    entries = [dict(batch=offline.catalog_batch(Path(path).absolute().parent.name), sha256=pin)
               for path, pin in extensions]
    document = dict(schema=offline.CHAIN_SCHEMA, inputs_sha256=checksum, extensions=entries)
    raw = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode()
    if len(raw) > offline.MAX_CHAIN_BYTES:
        raise ValueError("Catalog chain exceeds 1 MiB")
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--inputs", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--extend-catalog", nargs=2, required=True, action="append", metavar=("FILE", "SHA256"))
    parser.add_argument("--output", type=Path, required=True, help="New chain file outside the sealed store directories")
    args = parser.parse_args(argv)
    try:
        source, checksum = args.inputs
        inputs, store = offline.open_inputs(Path(source), checksum)
        output = args.output.absolute()
        if output != output.resolve() or any(output.is_relative_to(store.root / d) for d in ("manifests", "blobs")):
            raise ValueError("Keep the chain file outside sealed material directories")
        _, _, chain = offline.extended_catalog(store.root / inputs["material_catalog"], store, args.extend_catalog)
        raw = encode(checksum, args.extend_catalog)
        with output.open("xb") as stream:
            stream.write(raw)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(sha256=sha256(raw).hexdigest(), inputs_sha256=checksum, catalog_chain=chain), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
