from io import BytesIO

import pytest
from PIL import Image, ImageDraw


@pytest.fixture
def rgb_image_bytes() -> bytes:
    image = Image.new("RGB", (3000, 2000), (200, 120, 40))
    draw = ImageDraw.Draw(image)
    draw.rectangle((500, 500, 2500, 1500), fill=(60, 160, 60))
    draw.ellipse((1000, 700, 2000, 1300), fill=(240, 240, 220))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def rgba_image_bytes() -> bytes:
    image = Image.new("RGBA", (400, 300), (255, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((50, 50, 350, 250), fill=(30, 120, 220, 255))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def small_image_bytes() -> bytes:
    image = Image.new("RGB", (200, 100), (100, 100, 100))
    buffer = BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()
