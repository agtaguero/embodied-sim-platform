"""Prepare one private model qualification request for a reserved site release without contacting the site."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

if __package__:
    from . import main_release, site_delivery, site_image_values, site_promotion
    from . import site_build_evidence as evidence
else:
    import main_release
    import site_delivery
    import site_image_values
    import site_promotion
    import site_build_evidence as evidence


def draft(args):
    request = site_promotion.Request(args)
    # The orchestrator constructs a 128-character run identifier including a 42-character prefix.
    if (request.site.get("releaseHelm") or not re.fullmatch("[a-f0-9]{16}", args.model)
            or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.:-]{0,85}", args.trial)
            or args.action not in {"submit", "finish"}):
        raise ValueError("Expected a registered model, a trial and a single primary release")
    directory = main_release.store.directory(args.output.parent)
    if (directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077
            or directory.is_relative_to(request.ledger.parent) or os.path.lexists(args.output)):
        raise ValueError("Choose a new file in a private directory outside the site state")
    with site_delivery.writer(request.ledger.parent):
        updated = request.reservation(args.reservation_sha256)
        original = evidence._read(request.values_file, request.binding["accepted_values_sha256"])
        config = updated["clusterConfiguration"]
        selected = config.get("release_model_qualifications", {}).get(args.model)
        if (args.profile not in site_image_values.model_targets(original, updated)
                or selected and selected["profile_id"] != args.profile):
            raise ValueError("Expected the same changed model worker and fixed artifact")
        body = dict(model=args.model, profile=args.profile, trial=args.trial, action=args.action,
                    clusterConfiguration=config)
        request.guard(pending=True)
        checksum = main_release._install(args.output, body)
    return dict(schema="sim-platform-site-model-draft.v1", plan_sha256=request.token,
                reservation_sha256=args.reservation_sha256, revision=request.plan["revision"],
                action=args.action, output_sha256=checksum, submitted=False, qualified=False, deployed=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.set_defaults(command="draft-model", values=None)
    parser.add_argument("--site", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--accepted-values", required=True, type=Path)
    parser.add_argument("--from", dest="expected", required=True)
    parser.add_argument("--reservation-sha256", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--trial", required=True)
    parser.add_argument("--action", required=True, choices=("submit", "finish"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = draft(args)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        parser.error("Check the reserved site plan, pinned values, model target and private output")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
