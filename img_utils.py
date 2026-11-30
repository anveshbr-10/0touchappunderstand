"""Small shared helpers for embedding screenshots in the HTML outputs."""

from __future__ import annotations

import base64
import io
from pathlib import Path

PREVIEW_WIDTH = 480      # px; plenty for a side-by-side viewer, ~20x smaller than full PNGs
JPEG_QUALITY = 72


def preview_data_uri(path_str: str | None, width: int = PREVIEW_WIDTH) -> str:
    """Downscaled JPEG data URI for an image file, or "" if it's missing/unreadable."""
    if not path_str:
        return ""
    p = Path(path_str)
    if not p.exists():
        return ""
    try:
        from PIL import Image

        img = Image.open(p).convert("RGB")
        if img.width > width:
            img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:  # noqa: BLE001 -- a broken image shouldn't kill the whole report
        return ""
