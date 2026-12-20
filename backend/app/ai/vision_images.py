from __future__ import annotations

import io
import logging
import os
import tempfile
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from ..database import BACKEND_DIR
from ..image_files import InvalidImageError, inspect_image

logger = logging.getLogger(__name__)

VISION_CACHE_DIR = BACKEND_DIR / "data" / "ai_vision_cache"
MAX_VISION_IMAGE_BYTES = 2 * 1024 * 1024
VISION_IMAGE_TARGET_BYTES = int(MAX_VISION_IMAGE_BYTES * 0.9)
MAX_VISION_IMAGE_EDGE = 1600
MAX_SOURCE_IMAGE_PIXELS = 80_000_000

_THUMBNAIL_EDGES = (1600, 1280, 1024, 800, 640, 512, 384, 256)
_JPEG_QUALITIES = (85, 78, 70, 62, 54, 46)


@dataclass(frozen=True, slots=True)
class PreparedVisionImage:
    data: bytes = field(repr=False)
    content_type: str


def _cache_prefix(source_path: Path, size: int, mtime_ns: int) -> str:
    return f"{source_path.name}-{size}-{mtime_ns}-v1"


def _read_cached_thumbnail(
    cache_path: Path,
    *,
    max_bytes: int,
) -> bytes | None:
    try:
        payload = cache_path.read_bytes()
    except OSError:
        return None
    if (
        0 < len(payload) <= max_bytes
        and payload.startswith(b"\xff\xd8\xff")
    ):
        return payload
    try:
        cache_path.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def _write_cached_thumbnail(cache_path: Path, payload: bytes) -> None:
    temp_path: Path | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=cache_path.parent,
            prefix=f".{cache_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(payload)
            handle.flush()
            temp_path = Path(handle.name)
        os.replace(temp_path, cache_path)
    except OSError:
        logger.warning("Failed to cache AI vision thumbnail %s", cache_path.name)
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _to_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image.copy()
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    output = io.BytesIO()
    image.save(
        output,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=True,
    )
    return output.getvalue()


def _render_thumbnail(
    source_path: Path,
    *,
    max_edge: int,
    target_bytes: int,
) -> bytes | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter(
                "error",
                Image.DecompressionBombWarning,
            )
            with Image.open(source_path) as opened:
                if getattr(opened, "is_animated", False):
                    opened.seek(0)
                width, height = opened.size
                if (
                    width <= 0
                    or height <= 0
                    or width * height > MAX_SOURCE_IMAGE_PIXELS
                ):
                    return None
                oriented = ImageOps.exif_transpose(opened)
                try:
                    rgb_image = _to_rgb(oriented)
                finally:
                    if oriented is not opened:
                        oriented.close()
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
    ):
        return None

    try:
        sizes: list[int] = []
        for edge in _THUMBNAIL_EDGES:
            bounded_edge = max(1, min(edge, max_edge))
            if bounded_edge not in sizes:
                sizes.append(bounded_edge)

        for edge in sizes:
            resized = rgb_image.copy()
            try:
                resized.thumbnail(
                    (edge, edge),
                    Image.Resampling.LANCZOS,
                    reducing_gap=2.0,
                )
                for quality in _JPEG_QUALITIES:
                    payload = _encode_jpeg(resized, quality)
                    if len(payload) <= target_bytes:
                        return payload
            finally:
                resized.close()
    finally:
        rgb_image.close()
    return None


def prepare_vision_image(
    source_path: Path,
    *,
    cache_dir: Path,
    max_bytes: int = MAX_VISION_IMAGE_BYTES,
    target_bytes: int = VISION_IMAGE_TARGET_BYTES,
    max_edge: int = MAX_VISION_IMAGE_EDGE,
) -> PreparedVisionImage | None:
    """Return a model-safe image, preserving compliant originals unchanged."""
    if max_bytes <= 0 or target_bytes <= 0 or max_edge <= 0:
        return None
    try:
        stat = source_path.stat()
    except OSError:
        return None
    if not source_path.is_file() or stat.st_size <= 0:
        return None

    if stat.st_size <= max_bytes:
        try:
            source_payload = source_path.read_bytes()
            metadata = inspect_image(source_payload)
        except (InvalidImageError, OSError):
            return None
        if max(metadata.width, metadata.height) <= max_edge:
            return PreparedVisionImage(
                data=source_payload,
                content_type=metadata.content_type,
            )

    bounded_target = min(target_bytes, max_bytes)
    cache_path = (
        cache_dir
        / f"{_cache_prefix(source_path, stat.st_size, stat.st_mtime_ns)}.jpg"
    )
    cached = _read_cached_thumbnail(cache_path, max_bytes=max_bytes)
    if cached is not None:
        return PreparedVisionImage(data=cached, content_type="image/jpeg")

    payload = _render_thumbnail(
        source_path,
        max_edge=max_edge,
        target_bytes=bounded_target,
    )
    if payload is None or len(payload) > max_bytes:
        return None
    _write_cached_thumbnail(cache_path, payload)
    return PreparedVisionImage(data=payload, content_type="image/jpeg")


def remove_vision_cache_entries(
    source_path: Path,
    *,
    cache_dir: Path = VISION_CACHE_DIR,
) -> None:
    if not cache_dir.is_dir():
        return
    prefix = f"{source_path.name}-"
    temp_prefix = f".{prefix}"
    try:
        entries = list(cache_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        if not (
            entry.name.startswith(prefix)
            or entry.name.startswith(temp_prefix)
        ):
            continue
        try:
            if entry.is_file():
                entry.unlink(missing_ok=True)
        except OSError:
            logger.warning(
                "Failed to remove AI vision cache entry %s",
                entry.name,
            )


__all__ = [
    "MAX_SOURCE_IMAGE_PIXELS",
    "MAX_VISION_IMAGE_BYTES",
    "MAX_VISION_IMAGE_EDGE",
    "PreparedVisionImage",
    "VISION_CACHE_DIR",
    "VISION_IMAGE_TARGET_BYTES",
    "prepare_vision_image",
    "remove_vision_cache_entries",
]
