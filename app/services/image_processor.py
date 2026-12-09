import base64
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_LONG_SIDE = 1024
JPEG_QUALITY = 80


@dataclass(frozen=True)
class ProcessedImage:
    data: bytes
    base64_data: str
    mime_type: str
    width: int
    height: int


class ImageProcessor:
    def __init__(
        self,
        max_long_side: int = MAX_LONG_SIDE,
        jpeg_quality: int = JPEG_QUALITY,
    ) -> None:
        if max_long_side <= 0:
            raise ValueError("max_long_side must be positive")
        if not 1 <= jpeg_quality <= 100:
            raise ValueError("jpeg_quality must be between 1 and 100")
        self._max_long_side = max_long_side
        self._jpeg_quality = jpeg_quality

    def process(self, raw_image: bytes) -> ProcessedImage:
        if not raw_image:
            raise ValueError("Image data is empty")
        try:
            with Image.open(BytesIO(raw_image)) as source:
                image = ImageOps.exif_transpose(source)
                if image.mode in ("RGBA", "LA", "P"):
                    image = self._flatten_alpha(image)
                else:
                    image = image.convert("RGB")

                image.thumbnail(
                    (self._max_long_side, self._max_long_side), Image.Resampling.LANCZOS
                )

                buffer = BytesIO()
                image.save(
                    buffer,
                    format="JPEG",
                    quality=self._jpeg_quality,
                    optimize=True,
                )
                compressed = buffer.getvalue()
                width, height = image.size
        except UnidentifiedImageError as exc:
            raise ValueError("Unsupported or corrupted image format") from exc
        except OSError as exc:
            raise ValueError("Failed to process the image") from exc

        return ProcessedImage(
            data=compressed,
            base64_data=base64.b64encode(compressed).decode("ascii"),
            mime_type="image/jpeg",
            width=width,
            height=height,
        )

    def process_file(self, path: str | Path) -> ProcessedImage:
        return self.process(Path(path).read_bytes())

    @staticmethod
    def _flatten_alpha(image: Image.Image) -> Image.Image:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
