"""Reads the text on a screenshot with the text recognition built into Windows, in about 50 ms.

Open models small enough for a home graphics card aim badly at rows of a list, but choose well from written ones.
ponytail: Windows only. Elsewhere read() finds nothing and the model has just the picture, as before.
"""

import asyncio
import io
import logging

from PIL import Image

log = logging.getLogger("ocr")
_engine = None
_one_at_a_time = asyncio.Lock()  # Windows refuses a second text while it reads the first


def _start():
    global _engine
    if _engine is None:
        try:
            from winrt.windows.media.ocr import OcrEngine

            _engine = OcrEngine.try_create_from_user_profile_languages() or False
        except Exception as e:
            log.info("no text recognition: %r", e)
            _engine = False
    return _engine


def ready():
    return bool(_start())


async def read(jpeg):
    """Every line of text as (text, x, y) of its middle, from 0 to 1."""
    engine = _start()
    if not engine:
        return []
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter

    try:
        img = Image.open(io.BytesIO(jpeg)).convert("RGBA")
        writer = DataWriter()
        writer.write_bytes(img.tobytes("raw", "BGRA"))
        bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.BGRA8, *img.size)
        async with _one_at_a_time:
            found = await engine.recognize_async(bitmap)
    except Exception as e:
        log.warning("text recognition failed: %r", e)
        return []
    lines = []
    for line in found.lines:
        boxes = [word.bounding_rect for word in line.words]
        left, right = min(b.x for b in boxes), max(b.x + b.width for b in boxes)
        top, bottom = min(b.y for b in boxes), max(b.y + b.height for b in boxes)
        lines.append((line.text, (left + right) / 2 / img.width, (top + bottom) / 2 / img.height))
    return lines
