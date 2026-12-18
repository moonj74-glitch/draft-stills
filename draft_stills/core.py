"""Draft Stills — turn a Shot List Maker JSON's image prompts into candidate stills via
the OpenAI image API (BACKGROUND_OPENAI_API_KEY only). Preview by default; --run spends.
Nothing is auto-approved: every image lands in a NEW output folder as a candidate.

Pure helpers live here so tests need no network and no key.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SAFE_PROMPT_CHARS = re.compile(r"[^\w\s.,:;()'\"&/!?-]")


def load_shot_list(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return data.get("shot_list", data)


def image_prompts(shot_list: dict) -> list[dict]:
    """Collect ready-to-use image prompts: (shot, kind, prompt). Skips hero end-frames and lip-sync lines."""
    out = []
    for sec in shot_list.get("sections", []):
        for s in sec.get("shots", []):
            kind = s.get("kind", "still")
            prompt = (s.get("image_prompt") or "").strip()
            if not prompt:
                continue
            if kind == "hero_motion":
                prompt = f"Start frame for a motion shot. {prompt}"
            if kind == "lip_sync":
                continue  # needs a face reference, not a fresh generation
            out.append({"shot": s.get("shot"), "kind": kind, "prompt": prompt})
    return out


def safe_filename(shot, index: int) -> str:
    n = re.sub(r"[^\w-]+", "_", str(shot)).strip("_") or "shot"
    return f"{index:03d}_{n}.png"


# Verified against developers.openai.com on 2026-12-18 (see README):
# gpt-image-1 was shut down 2026-10-23; current image models are gpt-image-2 /
# gpt-image-2.5-* . Standard size values for image models: 1024x1024, 1536x1024,
# 1024x1536 (1792x1024 was a gpt-image-1-only size and is NOT valid now).
DEFAULT_MODEL = "gpt-image-2"
VALID_SIZES = ("1024x1024", "1536x1024", "1024x1536")
DEFAULT_SIZE = "1536x1024"  # landscape, valid on all current image models

# Token prices per 1M tokens. gpt-image-1 historical: $8 in / $32 out
# (developers.openai.com, 2026-12). gpt-image-2 price: DO NOT KNOW as of
# 2026-12-18 — costs are therefore logged from the response's usage tokens and
# only converted to USD when a price is known; the cap uses the conservative
# per-image estimate below.
PRICE_PER_MTOK = {"gpt-image-1": (8.0, 32.0)}

# Conservative worst-case per-image USD estimate used for the monthly cap check
# when the model's price is unknown. Labeled ESTIMATE in the usage log.
ESTIMATED_COST_PER_IMAGE = 0.25


def build_request_body(prompt: str, size: str = DEFAULT_SIZE, model: str = DEFAULT_MODEL,
                       quality: str = "medium") -> dict:
    return {"model": model, "prompt": prompt, "size": size, "n": 1,
            "quality": quality, "output_format": "png"}


IMAGE_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def find_reference_images(folder, song_title: str = None) -> list:
    """Reference stills for the image API: images named '<song title>.<ext>' in folder,
    or every image in the folder when no title is given."""
    d = Path(folder)
    if not d.is_dir():
        return []
    imgs = [p for p in sorted(d.iterdir()) if p.suffix.lower() in IMAGE_EXTS]
    if song_title:
        want = re.sub(r"[\s_]+", " ", song_title).strip().lower()
        named = [p for p in imgs if re.sub(r"[\s_]+", " ", p.stem).strip().lower() == want]
        imgs = named or imgs  # named match wins; otherwise all images are the reference set
    return imgs


EDITS_URL = "https://api.openai.com/v1/images/edits"
GENERATIONS_URL = "https://api.openai.com/v1/images/generations"


def build_edit_body(prompt: str, refs: list, size: str = DEFAULT_SIZE,
                    model: str = DEFAULT_MODEL, quality: str = "medium") -> tuple[str, str, bytes]:
    """Multipart/form-data body for POST /v1/images/edits (the edits endpoint —
    reference images belong there, not on /v1/images/generations).

    Returns (url, content_type, body). Pure function - tests need no network.
    Per the API reference, image parts are PNG/WEBP/JPG under 50 MB each.
    """
    boundary = "----vibe-draft-stills-boundary"
    parts = []
    for field, value in (("model", model), ("prompt", prompt), ("size", size),
                         ("n", "1"), ("quality", quality), ("output_format", "png")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode())
    for p in refs:
        mt = IMAGE_EXTS[p.suffix.lower()]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="{p.name}"\r\n'
                     f'Content-Type: {mt}\r\n\r\n'.encode() + p.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return EDITS_URL, f"multipart/form-data; boundary={boundary}", b"".join(parts)


def parse_image_response(payload: dict) -> tuple[bytes, dict]:
    """Extract PNG bytes and usage from an images API response (b64_json only).

    Returns (png_bytes, usage_dict). Usage may be absent — callers must treat
    missing usage as unknown, never as zero.
    """
    import base64
    data = payload.get("data") or []
    if not data:
        raise ValueError("image API returned no data")
    item = data[0]
    if not item.get("b64_json"):
        raise ValueError("image API returned a URL, not inline bytes; refusing to fetch it here")
    usage = payload.get("usage") or {}
    return base64.b64decode(item["b64_json"]), {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "total_tokens": usage.get("total_tokens"),
    }


def cost_from_usage(model: str, usage: dict) -> float | None:
    """USD from token usage when the model's price is known; None = DO NOT KNOW."""
    price = PRICE_PER_MTOK.get(model)
    if not price or not (usage.get("input_tokens") or usage.get("output_tokens")):
        return None
    pin, pout = price
    return ((usage.get("input_tokens") or 0) * pin + (usage.get("output_tokens") or 0) * pout) / 1_000_000


def estimated_image_cost(model: str) -> float:
    """Conservative flat per-image USD estimate for the cap check.

    ESTIMATE, not a quote: actual cost is computed from response usage tokens
    when the model price is known. The cap check uses this estimate so it never
    under-blocks a spend.
    """
    return ESTIMATED_COST_PER_IMAGE
