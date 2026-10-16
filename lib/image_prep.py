"""Photo preparation — orientation correction before extraction.

Riser photos arrive at arbitrary rotations depending on how the inspector
held the camera. The vision model reads painted markings far more reliably
when the text is upright, so every photo is auto-rotated on the way in.

Tesseract is an optional dependency: if it isn't installed, detection
returns 0 (no rotation) rather than failing, so the app still runs — the
extraction is just more likely to misread a sideways photo.

Previously lived in ``lib/batch.py``; it was the only part of that module
still in use once the batch UI was retired.
"""

from PIL import Image

_ROTATION_KEYWORDS = {
    "BOX",
    "PIN",
    "RH",
    "MT",
    "LP",
    "H1",
    "H2",
    "TI",
    "TC",
    "BM",
    "EC",
    "RFID",
    "LC",
    "AS",
}

_TESSERACT_AVAILABLE = None


def _check_tesseract():
    global _TESSERACT_AVAILABLE
    if _TESSERACT_AVAILABLE is not None:
        return _TESSERACT_AVAILABLE
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        _TESSERACT_AVAILABLE = True
    except Exception:
        _TESSERACT_AVAILABLE = False
    return _TESSERACT_AVAILABLE


def detect_text_rotation(image: Image.Image) -> int:
    """Detect the rotation needed to make text upright.

    Uses Tesseract OCR at 4 rotations on a small inverted crop,
    looking for known riser keywords. Returns 0, 90, 180, or 270.

    Returns 0 if Tesseract is not installed or detection fails.
    """
    if not _check_tesseract():
        return 0

    import pytesseract
    from PIL import ImageEnhance, ImageOps

    small = image.copy()
    small.thumbnail((500, 500), Image.LANCZOS)
    w, h = small.size
    crop = small.crop((0, 0, w, int(h * 0.35)))

    best_rot, best_score = 0, -1
    for degrees in [0, 90, 180, 270]:
        rotated = crop.rotate(-degrees, expand=True) if degrees else crop
        inv = ImageOps.invert(rotated.convert("L"))
        enhanced = ImageEnhance.Contrast(inv).enhance(2.5)
        try:
            text = pytesseract.image_to_string(enhanced, config="--psm 6 --oem 3").upper()
        except Exception:
            text = ""
        score = sum(1 for kw in _ROTATION_KEYWORDS if kw in text)
        if score > best_score:
            best_score = score
            best_rot = degrees

    return best_rot if best_score > 0 else 0


def auto_rotate_image(image: Image.Image) -> Image.Image:
    """Detect text rotation and apply it. Returns the rotated image."""
    if image is None:
        return None
    degrees = detect_text_rotation(image)
    if degrees == 0:
        return image
    return image.rotate(-degrees, expand=True)
