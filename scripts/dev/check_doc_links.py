#!/usr/bin/env python3
"""Check relative links and heading anchors in tracked Markdown files.

Read-only: lists Git-tracked ``*.md`` files, resolves every relative link target
inside the repository and, for Markdown targets, checks ``#anchor`` fragments
against GitHub-style heading slugs. External URLs and links inside fenced code
blocks or inline code are ignored. Exit status 1 means at least one broken link.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import re
import subprocess
import sys
import unicodedata
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
LINK = re.compile(r"!?\[(?:[^\]\\]|\\.)*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
INLINE_CODE = re.compile(r"(`+).+?\1")
EXTERNAL = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def slug(text):
    """Approximate GitHub heading anchors: lowercase, keep letters/digits/_/-."""
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.replace("`", "").lower()
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if char in " -" or char == "_" or category[0] in "LMN":
            kept.append(char)
    return "".join(kept).replace(" ", "-")


def markdown_lines(text):
    """Yield (line number, line) outside fenced code blocks."""
    fence = None
    for number, line in enumerate(text.splitlines(), start=1):
        match = FENCE.match(line)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = marker[0] * len(marker)
                continue
            if marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
                continue
        if fence is None:
            yield number, line


def anchors(path, cache):
    if path not in cache:
        seen = Counter()
        result = set()
        for _, line in markdown_lines(path.read_text(encoding="utf-8")):
            match = HEADING.match(line)
            if not match:
                continue
            base = slug(match.group(2))
            anchor = base if not seen[base] else f"{base}-{seen[base]}"
            seen[base] += 1
            result.add(anchor)
        for match in re.finditer(r"<a\s+(?:name|id)=\"([^\"]+)\"", path.read_text(encoding="utf-8")):
            result.add(match.group(1))
        cache[path] = result
    return cache[path]


def tracked_markdown(root):
    """Current Markdown, including new files; skip ignored dependency trees."""
    try:
        output = subprocess.run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.md"],
                                check=True, capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return sorted(path for path in root.rglob("*.md")
                      if not any(part.startswith(".") or part == "node_modules"
                                 for part in path.relative_to(root).parts))
    return sorted({root / name for name in output.decode("utf-8").split("\0") if name and (root / name).is_file()})


def check(root, files):
    root = root.resolve()
    cache = {}
    problems = []
    for path in files:
        relative = path.relative_to(root).as_posix()
        for number, line in markdown_lines(path.read_text(encoding="utf-8")):
            for match in LINK.finditer(INLINE_CODE.sub("", line)):
                target = match.group(1)
                if EXTERNAL.match(target) or target.startswith("//"):
                    continue
                location, _, fragment = target.partition("#")
                location = unquote(location)
                destination = (path.parent / location).resolve() if location else path
                if not destination.is_relative_to(root):
                    problems.append(f"{relative}:{number}: link leaves the repository: {target}")
                    continue
                if not destination.exists():
                    problems.append(f"{relative}:{number}: missing target: {target}")
                    continue
                if fragment and destination.suffix == ".md" and destination.is_file():
                    if unquote(fragment).lower() not in anchors(destination, cache):
                        problems.append(f"{relative}:{number}: missing anchor: {target}")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*", type=Path,
                        help="Markdown files to check (default: all Git-tracked *.md files)")
    args = parser.parse_args(argv)
    files = [path.resolve() for path in args.files] or tracked_markdown(ROOT)
    problems = check(ROOT, files)
    for problem in problems:
        print(problem)
    print(f"checked {len(files)} Markdown files, {len(problems)} broken links", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
