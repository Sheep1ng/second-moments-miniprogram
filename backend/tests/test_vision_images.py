from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from backend.app.ai.vision_images import (
    MAX_VISION_IMAGE_BYTES,
    MAX_VISION_IMAGE_EDGE,
    VISION_IMAGE_TARGET_BYTES,
    prepare_vision_image,
    remove_vision_cache_entries,
)


def write_noisy_png(path: Path) -> None:
    image = Image.effect_noise((2400, 1600), 100).convert("RGB")
    image.save(path, format="PNG")
    image.close()


class VisionImageTests(unittest.TestCase):
    def test_large_png_is_converted_and_cached_for_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "large.png"
            cache_dir = root / "cache"
            write_noisy_png(source)
            self.assertGreater(source.stat().st_size, MAX_VISION_IMAGE_BYTES)

            first = prepare_vision_image(source, cache_dir=cache_dir)
            self.assertIsNotNone(first)
            assert first is not None
            self.assertEqual(first.content_type, "image/jpeg")
            self.assertTrue(first.data.startswith(b"\xff\xd8\xff"))
            self.assertLessEqual(len(first.data), VISION_IMAGE_TARGET_BYTES)
            with Image.open(io.BytesIO(first.data)) as thumbnail:
                self.assertEqual(thumbnail.format, "JPEG")
                self.assertEqual(
                    max(thumbnail.size),
                    MAX_VISION_IMAGE_EDGE,
                )
                self.assertEqual(thumbnail.size, (1600, 1067))

            cache_entries = list(cache_dir.iterdir())
            self.assertEqual(len(cache_entries), 1)
            cached_mtime = cache_entries[0].stat().st_mtime_ns

            second = prepare_vision_image(source, cache_dir=cache_dir)
            self.assertIsNotNone(second)
            assert second is not None
            self.assertEqual(second.data, first.data)
            self.assertEqual(
                cache_entries[0].stat().st_mtime_ns,
                cached_mtime,
            )
            self.assertEqual(len(list(cache_dir.iterdir())), 1)

    def test_small_compatible_image_uses_original_without_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "small.png"
            cache_dir = root / "cache"
            image = Image.new("RGB", (320, 180), (63, 115, 184))
            image.save(source, format="PNG")
            image.close()

            prepared = prepare_vision_image(source, cache_dir=cache_dir)
            self.assertIsNotNone(prepared)
            assert prepared is not None
            self.assertEqual(prepared.content_type, "image/png")
            self.assertEqual(prepared.data, source.read_bytes())
            self.assertFalse(cache_dir.exists())

    def test_cache_entries_are_removed_with_source_image(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "photo.png"
            cache_dir = root / "cache"
            write_noisy_png(source)

            prepared = prepare_vision_image(source, cache_dir=cache_dir)
            self.assertIsNotNone(prepared)
            self.assertEqual(len(list(cache_dir.iterdir())), 1)

            remove_vision_cache_entries(source, cache_dir=cache_dir)
            self.assertEqual(list(cache_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
