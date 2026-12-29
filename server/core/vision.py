"""Seeing: send an image to a vision-capable model and get a text answer back."""
from __future__ import annotations

import base64
import io
import logging

from .config import CFG

log = logging.getLogger("vision")

DEFAULT_VISION = [
    {"provider": "groq", "model": "qwen/qwen3.8-27b"},
    {"provider": "gemini", "model": "gemini-flash-latest"},
    {"provider": "openrouter", "model": "google/gemini-flash-1.5"},
]


def _shrink(data: bytes, max_side: int = 1600) -> tuple[bytes, str]:
    """Any photo -> an upright JPEG no bigger than max_side (phone photos carry their rotation in EXIF; iPhone HEIC
    photos are read when pillow-heif is installed)."""
    try:
        from PIL import Image, ImageOps
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except Exception:
            pass

        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=85)
        return out.getvalue(), "image/jpeg"
    except Exception:
        return data, "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"


def _count(provider: str, model: str, r) -> None:
    """Every look goes on the cost meter (core/usage.py) like any other AI call."""
    try:
        from . import usage
        u = getattr(r, "usage", None)
        if u:
            usage.record(provider, model, int(getattr(u, "prompt_tokens", 0) or 0),
                         int(getattr(u, "completion_tokens", 0) or 0))
    except Exception as e:
        log.info("vision usage not counted: %s", e)


async def describe(data: bytes, question: str) -> str:
    from .brain import BRAIN, make_client

    img, mime = _shrink(data)
    url = f"data:{mime};base64,{base64.b64encode(img).decode()}"
    msgs = [{"role": "user", "content": [{"type": "text", "text": question + "\nAnswer concisely and precisely."},
                                         {"type": "image_url", "image_url": {"url": url}}]}]
    last = None
    for m in CFG.get_path("vision.models", DEFAULT_VISION):
        p, model = m["provider"], m["model"]
        if (p, model) in BRAIN.dead:
            continue
        try:
            r = await make_client(p).chat.completions.create(model=model, messages=msgs, max_tokens=800)
            _count(p, model, r)
            text = r.choices[0].message.content or ""
            import re
            return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip() or "(no answer)"
        except Exception as e:
            last = e
            log.warning("vision %s/%s failed: %s", p, model, str(e)[:200])
            if getattr(e, "status_code", None) == 404:
                BRAIN.dead.add((p, model))
    return f"I couldn't look at the image (all vision models failed: {last})."
