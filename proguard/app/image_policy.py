"""Image dedupe, old-image trimming, optional downscale, and text-size accounting."""

from __future__ import annotations

import base64
import hashlib
import io
import json
from typing import Any

DUP_PLACEHOLDER = "[[ProGuard: duplicate image omitted]]"
OLD_PLACEHOLDER = "[[ProGuard: earlier image omitted to save tokens]]"


def _walk(node: Any, out: list[tuple[list[Any], int, dict[str, Any]]]) -> None:
    if isinstance(node, list):
        for index, item in enumerate(node):
            if (
                isinstance(item, dict)
                and item.get("type") == "image"
                and isinstance(item.get("source"), dict)
            ):
                out.append((node, index, item))
            else:
                _walk(item, out)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key == "source" and isinstance(value, dict) and value.get("type") in {"base64", "url"}:
                continue
            _walk(value, out)


def find_images(body: dict[str, Any]) -> list[tuple[list[Any], int, dict[str, Any]]]:
    out: list[tuple[list[Any], int, dict[str, Any]]] = []
    _walk(body, out)
    return out


def _image_key(block: dict[str, Any]) -> str:
    source = block.get("source") if isinstance(block.get("source"), dict) else {}
    kind = str(source.get("type") or "")
    payload = source.get("data")
    if not isinstance(payload, str):
        payload = source.get("url")
    if not isinstance(payload, str) or not payload:
        return ""
    return hashlib.sha256((kind + "\x00" + payload).encode("utf-8", "ignore")).hexdigest()


def _payload_len(block: dict[str, Any]) -> int:
    source = block.get("source") if isinstance(block.get("source"), dict) else {}
    for key in ("data", "url"):
        value = source.get(key)
        if isinstance(value, str):
            return len(value)
    return 0


def text_bytes(body: dict[str, Any]) -> int:
    """Approximate non-image request size in UTF-8 bytes."""
    total = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    for _, _, block in find_images(body):
        total -= _payload_len(block)
    return max(0, total)


def _downscale(block: dict[str, Any], max_dim: int) -> bool:
    source = block.get("source")
    if not isinstance(source, dict) or source.get("type") != "base64":
        return False
    data = source.get("data")
    media_type = str(source.get("media_type") or "image/png")
    if not isinstance(data, str) or not data:
        return False
    try:
        from PIL import Image  # type: ignore

        raw = base64.b64decode(data, validate=False)
        image = Image.open(io.BytesIO(raw))
        if max(image.size) <= max_dim:
            return False
        image.thumbnail((max_dim, max_dim))
        out = io.BytesIO()
        if media_type in {"image/jpeg", "image/jpg"}:
            image.convert("RGB").save(out, format="JPEG", quality=85, optimize=True)
            media_type = "image/jpeg"
        else:
            image.save(out, format="PNG", optimize=True)
            media_type = "image/png"
        source["data"] = base64.b64encode(out.getvalue()).decode("ascii")
        source["media_type"] = media_type
        return True
    except Exception:
        return False


def apply_images(
    body: dict[str, Any],
    *,
    keep_last: int,
    max_images: int,
    dedupe: bool = True,
    downscale: bool = False,
    max_dimension: int = 1568,
) -> tuple[dict[str, Any], dict[str, int]]:
    images = find_images(body)
    stats = {
        "images_in": len(images),
        "images_kept": 0,
        "images_dropped": 0,
        "duplicates": 0,
        "bytes_saved": 0,
        "resized": 0,
    }
    if not images:
        return body, stats

    duplicate_indexes: set[int] = set()
    if dedupe:
        by_key: dict[str, list[int]] = {}
        for index, (_, _, block) in enumerate(images):
            key = _image_key(block)
            if key:
                by_key.setdefault(key, []).append(index)
        for indexes in by_key.values():
            for index in indexes[:-1]:
                duplicate_indexes.add(index)

    unique_indexes = [index for index in range(len(images)) if index not in duplicate_indexes]
    keep_count = max(0, min(int(keep_last), int(max_images)))
    keep_indexes = set(unique_indexes[-keep_count:]) if keep_count else set()

    for index, (container, position, block) in enumerate(images):
        if index in duplicate_indexes:
            stats["duplicates"] += 1
            stats["images_dropped"] += 1
            stats["bytes_saved"] += _payload_len(block)
            container[position] = {"type": "text", "text": DUP_PLACEHOLDER}
        elif index not in keep_indexes:
            stats["images_dropped"] += 1
            stats["bytes_saved"] += _payload_len(block)
            container[position] = {"type": "text", "text": OLD_PLACEHOLDER}
        else:
            stats["images_kept"] += 1
            if downscale and _downscale(block, int(max_dimension)):
                stats["resized"] += 1

    return body, stats
