"""Plan verified source adoption without overwriting data or deleting originals.

Run on an idle, host-audited scope. Application requires the reviewed plan hash
and an exclusive write-ahead journal. Old archive payload paths remain readable;
download-cache paths are removed only when their bytes enter formal storage.
Duplicate pruning is a separate operation using prune_validation_files.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.dev import compact_uv_cache as safe
from scripts.dev.prune_validation_files import append_record
from local_platform.generation import libero_registry_sources
from local_platform.generation.source_replay import inspect_source


def fingerprint(path):
    safe.regular_directory(path.parent)
    return safe.fingerprint(path)


def save(path, value):
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    with Path(path).open("xb") as stream:
        stream.write(data); stream.flush(); os.fsync(stream.fileno())
    return hashlib.sha256(data).hexdigest()


def plan(project, archive):
    project, archive = safe.regular_directory(project), safe.regular_directory(archive)
    if not archive.is_relative_to(project / '.local-data/retired-worktree-assets'):
        raise ValueError('Expected a retired worktree archive')
    installed = project / '.local-data/source-replay'
    rows, excluded = [], []
    # Registry equality and a fresh structural read distinguish official inputs
    # from arbitrary old folders. Keep the historical manifest byte-for-byte.
    for source in libero_registry_sources.definitions():
        old = archive / '.local-data/source-replay' / source['id']
        new = installed / source['id']
        if new.exists() or new.is_symlink() or not old.exists():
            continue
        manifest = old / 'manifest.json'
        value = json.loads(manifest.read_text())
        if value.get('source') != source or value.get('schema_version') != 'generation-source.v1':
            raise ValueError('Archived manifest differs from fixed registry: ' + str(old))
        payload = old / 'trajectory.h5'
        before = fingerprint(payload)
        if before['sha256'] != source['sha256'] or before['st_size'] != source['size_bytes']:
            raise ValueError('Archived official bytes differ: ' + str(payload))
        if inspect_source(source, old) != value['episodes']:
            raise ValueError('Archived episode index differs: ' + str(old))
        rows.append(dict(action='adopt', source=str(payload), destination=str(new/'trajectory.h5'),
                         fingerprint=before, manifest=str(manifest), manifest_fingerprint=fingerprint(manifest),
                         episodes=len(value['episodes'])))
    # Original ZIP/TAR releases may contain information outside selected replay
    # members. Retain whole releases alongside the already-installed dataset.
    by_size = {}
    for manifest in sorted(installed.glob('*/manifest.json')):
        value = json.loads(manifest.read_text()); source = value.get('source', {})
        if isinstance(source.get('archive'), dict):
            original = source['archive']
            suffix = Path(urlsplit(original['url']).path).suffix
            if suffix not in ('.zip', '.tar'):
                continue
            source = {**source, **original, 'archive':suffix[1:]}
        if source.get('archive') in ('zip', 'tar'):
            by_size.setdefault(source['size_bytes'], []).append((source, manifest))
    targets = set()
    for parent in (project/'.cache/downloads/source-replay', project/'.cache/downloads/robocasa',
                   archive/'.cache/downloads/source-replay'):
        for path in sorted(parent.rglob('*')):
            if not path.is_file() or path.is_symlink() or path.suffix not in ('.zip', '.tar'):
                continue
            choices = by_size.get(path.stat().st_size, [])
            before = fingerprint(path)
            matches = [(s, m) for s, m in choices if s['sha256'] == before['sha256']]
            if not matches:
                excluded.append(dict(path=str(path), reason='No exact installed original-release binding', fingerprint=before))
                continue
            source, manifest = matches[0]
            destination = manifest.parent / ('source.' + source['archive'])
            if destination.exists() or destination in targets:
                excluded.append(dict(path=str(path), reason='Retained counterpart exists or is planned; review for later duplicate pruning', fingerprint=before))
                continue
            targets.add(destination)
            rows.append(dict(action='retain_original', source=str(path), destination=str(destination),
                             fingerprint=before, manifest=str(manifest), manifest_fingerprint=fingerprint(manifest)))
    return dict(schema_version='official-source-consolidation.v1', project=str(project), archive=str(archive),
                entries=rows, preserved_for_review=excluded)


def preflight(value):
    if value.get('schema_version') != 'official-source-consolidation.v1':
        raise ValueError('Unsupported plan')
    project = safe.regular_directory(Path(value['project']))
    archive = safe.regular_directory(Path(value['archive']))
    if not archive.is_relative_to(project / '.local-data/retired-worktree-assets'):
        raise ValueError('Invalid archive root')
    targets = set()
    for row in value['entries']:
        source, destination, manifest = (Path(row[key]) for key in ('source', 'destination', 'manifest'))
        if row['action'] not in ('adopt', 'retain_original') or destination in targets:
            raise ValueError('Invalid or repeated operation')
        targets.add(destination)
        if not destination.is_relative_to(project / '.local-data/source-replay') or '..' in destination.parts:
            raise ValueError('Destination outside formal source storage')
        if not any(source.is_relative_to(p) for p in (archive/'.local-data/source-replay',
                archive/'.cache/downloads/source-replay', project/'.cache/downloads/source-replay', project/'.cache/downloads/robocasa')):
            raise ValueError('Source outside reviewed migration scopes')
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        if row['action'] == 'adopt':
            if destination.parent.exists() or destination.parent.is_symlink():
                raise FileExistsError(destination.parent)
            safe.regular_directory(destination.parent.parent)
        else:
            safe.regular_directory(destination.parent)
        # Planning reads every byte. Reuse that reviewed digest only while all
        # identity fields (including ctime) still match; publication below does
        # another full digest read at the destination. Avoid a third disk pass.
        for path, expected in ((source, row['fingerprint']), (manifest, row['manifest_fingerprint'])):
            safe.regular_directory(path.parent)
            safe.attested_fingerprint(path, expected)
        if source.stat().st_dev != destination.parent.parent.stat().st_dev:
            raise ValueError('Migration requires the same filesystem')
    return value


def apply(value, journal):
    preflight(value)
    with Path(journal).open('x') as stream:
        append_record(stream, dict(event='preflight_passed', entries=len(value['entries'])))
        for row in value['entries']:
            source, destination, manifest = (Path(row[key]) for key in ('source', 'destination', 'manifest'))
            safe.attested_fingerprint(source, row['fingerprint'])
            safe.attested_fingerprint(manifest, row['manifest_fingerprint'])
            append_record(stream, dict(event='intent', **row))
            if row['action'] == 'adopt':
                destination.parent.mkdir()
                with (destination.parent/'manifest.json').open('xb') as output:
                    output.write(manifest.read_bytes()); output.flush(); os.fsync(output.fileno())
            # link() provides no-overwrite publication and retains the original
            # until content is reachable at its formal location.
            os.link(source, destination, follow_symlinks=False)
            source.unlink()
            if row['action'] == 'adopt':
                source.symlink_to(os.path.relpath(destination, source.parent))
            after = fingerprint(destination)
            if (after['sha256'], after['st_size']) != (row['fingerprint']['sha256'], row['fingerprint']['st_size']):
                raise ValueError('Readback mismatch; stop and inspect journal')
            for parent in {source.parent, destination.parent}:
                with safe.directory_fd(parent) as descriptor:
                    os.fsync(descriptor)
            append_record(stream, dict(event='completed', source=str(source), destination=str(destination), fingerprint=after))
    return len(value['entries'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path)
    parser.add_argument('--archive', type=Path)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expect-plan-sha256')
    parser.add_argument('--journal', type=Path)
    args = parser.parse_args()
    if args.apply:
        raw = args.plan.read_bytes()
        if not args.journal or hashlib.sha256(raw).hexdigest() != args.expect_plan_sha256:
            parser.error('Application requires the reviewed plan SHA256 and a new journal')
        print(json.dumps({'completed': apply(json.loads(raw), args.journal)}))
    else:
        if not args.project or not args.archive:
            parser.error('Planning requires --project and --archive')
        value = plan(args.project, args.archive)
        print(json.dumps({'entries':len(value['entries']), 'sha256':save(args.plan, value)}))


if __name__ == '__main__':
    main()
