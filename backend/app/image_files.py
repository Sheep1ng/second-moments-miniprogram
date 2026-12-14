from __future__ import annotations

from dataclasses import dataclass

SUPPORTED_IMAGE_CONTENT_TYPES = frozenset(
    {
        "image/gif",
        "image/jpeg",
        "image/png",
        "image/webp",
    }
)

IMAGE_EXTENSIONS = {
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

_JPEG_SOF_MARKERS = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
)


class InvalidImageError(ValueError):
    pass


@dataclass(frozen=True)
class ImageMetadata:
    content_type: str
    extension: str
    width: int
    height: int


def inspect_image(payload: bytes) -> ImageMetadata:
    if payload.startswith(b"\xff\xd8\xff"):
        width, height = _jpeg_dimensions(payload)
        return _build_metadata("image/jpeg", width, height)

    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        width, height = _png_dimensions(payload)
        return _build_metadata("image/png", width, height)

    if payload.startswith((b"GIF87a", b"GIF89a")):
        width, height = _gif_dimensions(payload)
        return _build_metadata("image/gif", width, height)

    if (
        len(payload) >= 16
        and payload[:4] == b"RIFF"
        and payload[8:12] == b"WEBP"
    ):
        width, height = _webp_dimensions(payload)
        return _build_metadata("image/webp", width, height)

    raise InvalidImageError("unsupported image format")


def _build_metadata(content_type: str, width: int, height: int) -> ImageMetadata:
    if width <= 0 or height <= 0:
        raise InvalidImageError("image dimensions must be positive")
    return ImageMetadata(
        content_type=content_type,
        extension=IMAGE_EXTENSIONS[content_type],
        width=width,
        height=height,
    )


def _png_dimensions(payload: bytes) -> tuple[int, int]:
    if len(payload) < 24 or payload[12:16] != b"IHDR":
        raise InvalidImageError("invalid png header")
    width = int.from_bytes(payload[16:20], "big")
    height = int.from_bytes(payload[20:24], "big")
    return width, height


def _gif_dimensions(payload: bytes) -> tuple[int, int]:
    if len(payload) < 10:
        raise InvalidImageError("invalid gif header")
    width = int.from_bytes(payload[6:8], "little")
    height = int.from_bytes(payload[8:10], "little")
    return width, height


def _jpeg_dimensions(payload: bytes) -> tuple[int, int]:
    offset = 2
    payload_length = len(payload)

    while offset < payload_length:
        if payload[offset] != 0xFF:
            offset += 1
            continue

        while offset < payload_length and payload[offset] == 0xFF:
            offset += 1
        if offset >= payload_length:
            break

        marker = payload[offset]
        offset += 1
        if marker in {0x01, 0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0xDA:
            break
        if offset + 2 > payload_length:
            break

        segment_length = int.from_bytes(payload[offset : offset + 2], "big")
        if segment_length < 2 or offset + segment_length > payload_length:
            break
        if marker in _JPEG_SOF_MARKERS and segment_length >= 7:
            height = int.from_bytes(payload[offset + 3 : offset + 5], "big")
            width = int.from_bytes(payload[offset + 5 : offset + 7], "big")
            return width, height
        offset += segment_length

    raise InvalidImageError("jpeg dimensions not found")


def _webp_dimensions(payload: bytes) -> tuple[int, int]:
    if len(payload) < 30:
        raise InvalidImageError("invalid webp header")

    chunk_type = payload[12:16]
    if chunk_type == b"VP8X":
        width = int.from_bytes(payload[24:27], "little") + 1
        height = int.from_bytes(payload[27:30], "little") + 1
        return width, height

    if chunk_type == b"VP8 " and payload[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(payload[26:28], "little") & 0x3FFF
        height = int.from_bytes(payload[28:30], "little") & 0x3FFF
        return width, height

    if chunk_type == b"VP8L" and payload[20] == 0x2F:
        bitstream = int.from_bytes(payload[21:25], "little")
        width = (bitstream & 0x3FFF) + 1
        height = ((bitstream >> 14) & 0x3FFF) + 1
        return width, height

    raise InvalidImageError("unsupported webp encoding")
