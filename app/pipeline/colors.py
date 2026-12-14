import io
import logging

from PIL import Image

logger = logging.getLogger(__name__)


def dominant_colors(png_bytes: bytes, num_colors: int = 5) -> list[str]:
    """The main colours of an image as hex, most frequent first."""
    try:
        image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        image.thumbnail((200, 200))
        quantized = image.quantize(colors=num_colors, method=Image.Quantize.MEDIANCUT)
        palette = quantized.getpalette()
        counts = sorted(quantized.getcolors(), reverse=True)
        return ["#{:02x}{:02x}{:02x}".format(*palette[i * 3 : i * 3 + 3]) for _, i in counts[:num_colors]]
    except (OSError, ValueError) as exc:
        logger.warning("could not read colours from the screenshot: %s", exc)
        return []
