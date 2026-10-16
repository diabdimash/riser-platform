"""The vision-model seam: everything that talks to the vision model.

``extraction.py`` interprets the model's answer (JSON recovery, finding
parsing, signature handling). This module owns the other half — the
*transport*: encoding the image, calling the model, and unwrapping the
raw text out of the provider's response.

The seam is the :class:`VisionExtractor` interface::

    extract(img: PIL.Image, prompt: str) -> str      # raw model text

``extract`` returns the model's raw text (which is *meant* to be JSON but
often arrives wrapped in ```json fences or with trailing prose). Cleaning
and parsing that text is deliberately left to ``extraction.py`` so it
stays in the pure, testable zone.

Two adapters satisfy the interface:

  * :class:`ApiVisionExtractor` — the real one; owns the
    API client, the vision-model id, base64 encoding, the wire
    ``media_type``, and the ``msg.content[0].text`` response-shape
    assumption (guarded, so a malformed response fails as a readable
    :class:`VisionExtractorError` instead of a cryptic ``IndexError``).
  * ``FakeVisionExtractor`` (under ``tests/``) — returns canned strings so
    the whole extract → parse → fill pipeline can be tested without the
    network.

The adapter is riser-model agnostic: it never hears "HMF" or "FTH". The
caller resolves the riser model to a prompt and hands only that prompt in.
"""

from __future__ import annotations

import base64
from io import BytesIO
from typing import Protocol

from PIL import Image

from .config import VISION_MAX_TOKENS, VISION_MODEL


class VisionExtractorError(Exception):
    """Raised when the vision model's response can't be read.

    Today this covers an unexpected response shape (empty content, or a
    first content block that isn't text). Network/transport errors from
    the underlying client still propagate as their own exception types —
    retry/backoff classification is a deliberate non-goal here and would
    live in the real adapter if it were ever wanted.
    """


class VisionExtractor(Protocol):
    """The seam. An image plus a prompt in, the model's raw text out.

    Structural — an adapter satisfies this just by having a matching
    ``extract`` method; no inheritance required.
    """

    def extract(self, img: Image.Image, prompt: str) -> str: ...


def _image_to_base64(img: Image.Image) -> str:
    """Encode a PIL image as base64 JPEG, downsampling very large photos.

    The 2400-px long-side cap is chosen as a balance between pixel
    fidelity and token cost. Lane-shift errors (the model assigning one
    painted row's content to the wrong component) come from poor vertical
    discrimination between adjacent rows — too low a resolution and rows
    blur into each other. 2400 keeps each painted character recognisable
    on typical riser-photo crops without blowing up the input token count.
    """
    buf = BytesIO()
    if img.mode != "RGB":
        img = img.convert("RGB")
    if max(img.size) > 2400:
        img.thumbnail((2400, 2400), Image.LANCZOS)
    img.save(buf, format="JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


class ApiVisionExtractor:
    """Real adapter — sends the photo to the vision model's API.

    Owns the vision-model id and token cap (defaulted from
    ``lib/config.py``), so "which model" is configured in exactly
    one place. Constructed once with an API key; the client is reused
    across calls.
    """

    def __init__(
        self,
        api_key: str,
        model_id: str = VISION_MODEL,
        max_tokens: int = VISION_MAX_TOKENS,
    ):
        # Imported here rather than at module top so importing this module
        # (e.g. for the interface or the fake) doesn't require the client
        # to be constructable.
        from anthropic import Anthropic

        self.model_id = model_id
        self.max_tokens = max_tokens
        self._client = Anthropic(api_key=api_key)

    def extract(self, img: Image.Image, prompt: str) -> str:
        b64 = _image_to_base64(img)
        msg = self._client.messages.create(
            model=self.model_id,
            max_tokens=self.max_tokens,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": b64,
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        )
        try:
            text = msg.content[0].text
        except (AttributeError, IndexError, TypeError) as e:
            raise VisionExtractorError(
                f"Vision model returned an unreadable response shape: {e}"
            ) from e
        return text.strip()
