# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""OpenAI-compatible image generation provider.

Calls /v1/images/generations — works with OpenAI, Together AI,
OpenRouter, and any compatible endpoint.
"""

import base64
import logging
import re
import tempfile
from typing import Dict, List, Optional, Tuple

from nelson_mcp.framework.http_client import http_json
from nelson_mcp.modules.ai_images.provider_base import ImageProvider

log = logging.getLogger("nelson.images.openai")


class OpenAIImageProvider(ImageProvider):
    """Image generation via an OpenAI-compatible endpoint."""

    name = "openai"

    def __init__(self, config_dict: Dict) -> None:
        self._config = config_dict

    def generate(self, prompt: str, width: int = 1024, height: int = 1024,
                 model: Optional[str] = None,
                 **kwargs) -> Tuple[List[str], Optional[str]]:
        """Generate an image via /v1/images/generations."""
        endpoint = self._config.get("endpoint") or "https://api.openai.com/v1"
        api_key = self._config.get("api_key") or ""
        model_name = model or self._config.get("model") or ""

        body = {"prompt": prompt, "n": 1}
        if is_gpt_image(model_name):
            # GPT image models always answer in base64 and refuse a size
            # outside their limits; response_format is for retired models.
            body["size"] = "%dx%d" % gpt_image_size(width, height)
        else:
            body["size"] = "%dx%d" % (width, height)
            body["response_format"] = "url"
        if model_name:
            body["model"] = model_name

        headers = {}
        if api_key:
            headers["Authorization"] = "Bearer %s" % api_key

        try:
            status, result = http_json(
                endpoint, "POST", "/images/generations",
                body=body, headers=headers, timeout=120,
            )

            if status != 200:
                err_text = result if isinstance(result, str) else str(result)
                return [], "HTTP %d: %s" % (status, err_text[:200])

            if not isinstance(result, dict):
                return [], "Unexpected response format"

            for img in (result.get("data") or []):
                b64 = img.get("b64_json")
                if b64:
                    return _save_b64(b64), None
                url = img.get("url")
                if url:
                    if "data:image" in url:
                        match = re.search(
                            r'base64,([A-Za-z0-9+/=]+)', url)
                        if match:
                            return _save_b64(match.group(1)), None
                    return _save_url(url), None

            return [], "No image data in response"

        except Exception as e:
            log.exception("Image generation failed")
            return [], str(e)

    def check(self) -> Tuple[bool, str]:
        endpoint = self._config.get("endpoint") or ""
        if not endpoint:
            return (False, "No endpoint configured")
        api_key = self._config.get("api_key") or ""
        if not api_key:
            return (False, "No API key configured")
        return (True, "")


def is_gpt_image(model_name: str) -> bool:
    """True for OpenAI's GPT image models (gpt-image-*)."""
    return (model_name or "").lower().startswith("gpt-image")


# Custom sizes for GPT image models: both edges multiples of 16 and at most
# 3840, aspect ratio between 1:3 and 3:1, 655,360 to 8,294,400 pixels.
_EDGE_STEP, _EDGE_MAX = 16, 3840
_PIXELS_MIN, _PIXELS_MAX = 655360, 8294400


def gpt_image_size(width: int, height: int) -> Tuple[int, int]:
    """The nearest size a GPT image model accepts, keeping the shape."""
    width, height = max(1, int(width)), max(1, int(height))
    ratio = min(max(width / height, 1 / 3), 3)
    pixels = min(max(width * height, _PIXELS_MIN), _PIXELS_MAX)
    w = (pixels * ratio) ** 0.5
    h = w / ratio
    scale = min(1.0, _EDGE_MAX / max(w, h))
    w, h = w * scale, h * scale

    def snap(v):
        return max(_EDGE_STEP, int(round(v / _EDGE_STEP)) * _EDGE_STEP)
    w, h = snap(w), snap(h)
    # Snapping can cross the limits: trim the longer edge back into the
    # aspect ratio, then grow the shorter one over the pixel floor.
    while w > 3 * h:
        w -= _EDGE_STEP
    while h > 3 * w:
        h -= _EDGE_STEP
    while w * h < _PIXELS_MIN:
        if w <= h:
            w += _EDGE_STEP
        else:
            h += _EDGE_STEP
    while w * h > _PIXELS_MAX:
        if w >= h:
            w -= _EDGE_STEP
        else:
            h -= _EDGE_STEP
    return w, h


def _save_b64(b64_data: str) -> List[str]:
    with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp:
        tmp.write(base64.b64decode(b64_data))
        return [tmp.name]


def _save_url(url: str) -> List[str]:
    from nelson_mcp.framework.http import sync_request
    with tempfile.NamedTemporaryFile(delete=False, suffix=".webp") as tmp:
        tmp.write(sync_request(url, parse_json=False))
        return [tmp.name]
