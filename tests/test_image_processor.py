import base64
from io import BytesIO

import pytest
from PIL import Image

from app.services.image_processor import ImageProcessor


def test_resizes_large_image_long_side_to_1024(rgb_image_bytes: bytes) -> None:
    processor = ImageProcessor()
    processed = processor.process(rgb_image_bytes)

    assert max(processed.width, processed.height) <= 1024
    assert processed.mime_type == "image/jpeg"

    with Image.open(BytesIO(processed.data)) as image:
        assert image.format == "JPEG"
        assert image.mode == "RGB"
        assert max(image.size) <= 1024
        assert image.size == (processed.width, processed.height)


def test_preserves_aspect_ratio(rgb_image_bytes: bytes) -> None:
    processor = ImageProcessor()
    processed = processor.process(rgb_image_bytes)
    assert processed.width > processed.height
    ratio = processed.width / processed.height
    assert abs(ratio - 3000 / 2000) < 0.01


def test_converts_rgba_png_to_rgb_jpeg(rgba_image_bytes: bytes) -> None:
    processor = ImageProcessor()
    processed = processor.process(rgba_image_bytes)

    with Image.open(BytesIO(processed.data)) as image:
        assert image.format == "JPEG"
        assert image.mode == "RGB"

    decoded = base64.b64decode(processed.base64_data)
    assert decoded == processed.data


def test_does_not_upscale_small_image(small_image_bytes: bytes) -> None:
    processor = ImageProcessor()
    processed = processor.process(small_image_bytes)
    assert (processed.width, processed.height) == (200, 100)


def test_quality_and_max_side_are_configurable(rgb_image_bytes: bytes) -> None:
    processor = ImageProcessor(max_long_side=200, jpeg_quality=50)
    processed = processor.process(rgb_image_bytes)
    assert max(processed.width, processed.height) <= 200


def test_base64_matches_jpeg_output(rgb_image_bytes: bytes) -> None:
    processor = ImageProcessor()
    processed = processor.process(rgb_image_bytes)
    assert processed.data.startswith(b"\xff\xd8")
    assert base64.b64decode(processed.base64_data) == processed.data


def test_rejects_empty_and_invalid_data() -> None:
    processor = ImageProcessor()
    with pytest.raises(ValueError):
        processor.process(b"")
    with pytest.raises(ValueError):
        processor.process(b"this is definitely not an image")


def test_invalid_configuration() -> None:
    with pytest.raises(ValueError):
        ImageProcessor(max_long_side=0)
    with pytest.raises(ValueError):
        ImageProcessor(jpeg_quality=0)
