"""Check local mesh/material dependency graphs without invoking asset loaders."""
from __future__ import annotations

import json
from pathlib import Path
import shlex
import struct
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

TEXT_BUDGET = 32 * 1024**2
LEAVES = {".stl", ".ply", ".bin", ".png", ".jpg", ".jpeg", ".bmp", ".tga", ".dds", ".hdr", ".exr", ".ktx", ".ktx2", ".webp"}


def _text(path):
    if path.stat().st_size > TEXT_BUDGET:
        raise ValueError("Source mesh/material metadata exceeds the parsing budget")
    return path.read_text(encoding="utf-8")


def _gltf(path):
    if path.suffix.lower() == ".gltf":
        return json.loads(_text(path))
    with path.open("rb") as stream:
        header = stream.read(12)
        if len(header) != 12:
            raise ValueError("Truncated GLB asset header")
        magic, version, total = struct.unpack("<4sII", header)
        if magic != b"glTF" or version != 2 or total != path.stat().st_size:
            raise ValueError("Unsupported or incomplete GLB asset")
        model = None
        while stream.tell() < total:
            chunk = stream.read(8)
            if len(chunk) != 8:
                raise ValueError("Truncated GLB asset chunk")
            size, kind = struct.unpack("<II", chunk)
            if stream.tell() + size > total:
                raise ValueError("Truncated GLB asset payload")
            if kind == 0x4E4F534A:
                if model is not None or size > TEXT_BUDGET:
                    raise ValueError("Invalid or oversized GLB JSON metadata")
                model = json.loads(stream.read(size))
            else:
                stream.seek(size, 1)
        if model is None:
            raise ValueError("Missing GLB JSON metadata")
        return model


def _references(path):
    suffix = path.suffix.lower()
    if suffix == ".dae":
        model = ET.fromstring(_text(path))
        # Only image initializers are resources; surface initializers are local IDs.
        for image in model.iter():
            if image.tag.rsplit("}", 1)[-1] != "image":
                continue
            for node in image:
                if node.tag.rsplit("}", 1)[-1] == "init_from":
                    value = node.text or ""
                    if list(node):
                        value = next((child.text or "" for child in node
                                      if child.tag.rsplit("}", 1)[-1] == "ref"), "")
                    yield value, False
    elif suffix in {".obj", ".mtl"}:
        for line in _text(path).splitlines():
            tokens = shlex.split(line, comments=True)
            if not tokens:
                continue
            keyword = tokens[0].lower()
            if suffix == ".obj" and keyword == "mtllib":
                for token in tokens[1:]:
                    yield token, False
            elif suffix == ".mtl" and (keyword.startswith("map_") or keyword in {"bump", "disp", "decal", "norm", "refl"}):
                index = 1
                while index < len(tokens) and tokens[index].startswith("-"):
                    option = tokens[index].lower()
                    index += 1
                    if option in {"-o", "-s", "-t"}:
                        start = index
                        while index < len(tokens) and index - start < 3:
                            try:
                                float(tokens[index])
                            except ValueError:
                                break
                            index += 1
                        if index == start:
                            raise ValueError("Invalid MTL texture option")
                    elif option in {"-mm", "-blendu", "-blendv", "-cc", "-clamp", "-boost", "-bm", "-texres", "-imfchan", "-type"}:
                        index += 2 if option == "-mm" else 1
                    else:
                        raise ValueError("Unsupported MTL texture option")
                if index >= len(tokens):
                    raise ValueError("Missing MTL texture filename")
                yield " ".join(tokens[index:]), False
    elif suffix in {".glb", ".gltf"}:
        model = _gltf(path)
        for field in ("buffers", "images"):
            for item in model.get(field, []):
                if "uri" in item:
                    yield item["uri"], True
    elif suffix not in LEAVES:
        raise ValueError("Unsupported source mesh/material file type: " + suffix)


def validate_asset_references(paths, root):
    """Every reachable file must stay inside the frozen, regular-file robot tree."""
    root = Path(root).resolve()
    pending, visited = list(paths), set()
    try:
        while pending:
            path = Path(pending.pop()).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("Source mesh/material reference escapes or is missing")
            if path in visited:
                continue
            visited.add(path)
            if len(visited) > 10000:
                raise ValueError("Source mesh/material reference budget exceeded")
            for value, inline_allowed in _references(path):
                if not isinstance(value, str) or not value.strip() or len(value) > TEXT_BUDGET:
                    raise ValueError("Invalid source mesh/material resource reference")
                value = value.strip()
                if inline_allowed and value.startswith("data:"):
                    continue  # Embedded bytes are covered by the containing file digest.
                uri = urlsplit(value)
                if uri.scheme or uri.netloc or uri.query or uri.fragment or Path(value).is_absolute() or "\\" in value or "%" in value:
                    raise ValueError("Source mesh/material reference escapes or uses an unsupported URI")
                pending.append(path.parent / value)
    except (ET.ParseError, UnicodeError, json.JSONDecodeError, AttributeError, TypeError) as exc:
        raise ValueError("Invalid source mesh/material metadata") from exc
