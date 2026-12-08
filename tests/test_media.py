import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from slipbot.media import MediaProcessor


class UploadedImageDeduplicationTests(unittest.TestCase):
    def test_oversized_image_dimensions_are_rejected_before_processing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image_path = root / "large.png"
            Image.new("RGB", (100, 100), "white").save(image_path)
            processor = MediaProcessor(root / "frames", max_image_pixels=5_000)

            with self.assertRaisesRegex(Exception, "pixel limit"):
                processor.prepare_images([image_path])

    def test_similar_layout_with_different_text_is_not_deduplicated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first.png"
            second = root / "second.png"
            for path, text in ((first, "BET A"), (second, "BET B")):
                image = Image.new("RGB", (600, 1200), "white")
                draw = ImageDraw.Draw(image)
                draw.rectangle((0, 0, 599, 140), fill="black")
                draw.text((40, 300), text, fill="black")
                image.save(path)

            processor = MediaProcessor(root / "work")
            frames = processor.prepare_images([first, second])
            self.assertEqual(len(frames), 2)

    def test_byte_identical_upload_is_deduplicated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "first.png"
            duplicate = root / "duplicate.png"
            Image.new("RGB", (100, 100), "white").save(first)
            duplicate.write_bytes(first.read_bytes())

            processor = MediaProcessor(root / "work")
            frames = processor.prepare_images([first, duplicate])
            self.assertEqual(len(frames), 1)


if __name__ == "__main__":
    unittest.main()
