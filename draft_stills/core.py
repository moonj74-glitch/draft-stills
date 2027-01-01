"""Draft Stills — turn a Shot List Maker JSON's image prompts into candidate stills via
the OpenAI image API (BACKGROUND_OPENAI_API_KEY only). Preview by default; --run spends.
Nothing is auto-approved: every image lands in a NEW output folder as a candidate.
Author: Vibe Computer Code.

Pure helpers live here so tests need no network and no key.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from pathlib import Path

from .resume_png import readable_png

SAFE_PROMPT_CHARS = re.compile(r"[^\w\s.,:;()'\"&/!?-]")


def load_shot_list(path: Path) -> dict:
    """The shot list, or a ValueError saying what is wrong with the file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{Path(path).name} has a typo or is cut short near line {exc.lineno}: {exc.msg}") from exc
    except RecursionError:
        raise ValueError(f"{Path(path).name} is not a shot list: it is nested too deeply to read") from None
    shot_list = data.get("shot_list", data) if isinstance(data, dict) else data
    if not isinstance(shot_list, dict) or not isinstance(shot_list.get("sections"), list):
        raise ValueError(f"{Path(path).name} is not a shot list: it has no sections")
    if shot_list.get("song_title") is not None and not isinstance(shot_list["song_title"], str):
        raise ValueError(f"{Path(path).name}: the song title should be text")
    seen: set[str] = set()
    for number, section in enumerate(shot_list["sections"], 1):
        shots = section.get("shots") if isinstance(section, dict) else None
        if not isinstance(shots, list) or not all(isinstance(shot, dict) for shot in shots):
            raise ValueError(f"section {number} of the shot list has no proper list of shots")
        for shot in shots:
            label = shot.get("shot")
            if isinstance(label, bool) or not isinstance(label, (int, str)) or not str(label).strip():
                raise ValueError(f"section {number} has a shot without a number")
            name = unicodedata.normalize("NFC", str(label))  # an accent typed two ways is one shot
            if name in seen:
                # Results are recorded by shot number, so two shots with one number can't be told apart
                raise ValueError(f"two shots are numbered {label}; renumber the shot list first")
            seen.add(name)
            for key in ("image_prompt", "end_frame_prompt", "motion_prompt"):
                if shot.get(key) is not None and not isinstance(shot[key], str):
                    raise ValueError(f"shot {label}: {key} should be text")
    return shot_list


END_FRAME_HANDOFF_REQUIRED = "NOT_GENERATED__ANIMATION_HANDOFF_REQUIRED"
END_FRAME_NOT_APPLICABLE = "NOT_APPLICABLE__NO_END_FRAME_PROMPT"


def end_frame_handoff(shot: dict) -> dict:
    """Preserve end-frame ownership without generating or sending an end frame."""
    end_prompt = shot.get("end_frame_prompt") or ""
    return {
        "end_frame_prompt": end_prompt,
        "motion_prompt": shot.get("motion_prompt") or "",
        "end_frame_status": (END_FRAME_HANDOFF_REQUIRED if str(end_prompt).strip()
                             else END_FRAME_NOT_APPLICABLE),
    }


def animation_handoff(shot_list: dict) -> list[dict]:
    """Inventory every shot, including skipped/lip-sync shots, for later animation."""
    rows = []
    for sec in shot_list.get("sections", []):
        for shot in sec.get("shots", []):
            rows.append({"shot": shot.get("shot"), "kind": shot.get("kind", "still"),
                         **end_frame_handoff(shot)})
    return rows


def image_prompts(shot_list: dict) -> list[dict]:
    """Collect start-frame prompts plus handoff metadata; never generate end frames.

    Lip-sync lines are skipped because they need a face reference, not a fresh
    generation. Their end/motion metadata remains available via animation_handoff.
    """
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
            out.append({"shot": s.get("shot"), "kind": kind, "prompt": prompt,
                        **end_frame_handoff(s)})
    return out


def safe_filename(shot, index: int) -> str:
    n = re.sub(r"[^\w-]+", "_", unicodedata.normalize("NFC", str(shot))).strip("_") or "shot"
    return f"{index:03d}_{n}.png"


# Verified against developers.openai.com on 2026-12-26 (see README):
# gpt-image-1 was shut down 2026-10-23, and gpt-image-2 shuts down 2027-02-10; OpenAI
# names gpt-image-2.6-sunburst / -flare instead. Standard size values: 1024x1024, 1536x1024,
# 1024x1536 (1792x1024 was a gpt-image-1-only size and is NOT valid now).
DEFAULT_MODEL = "gpt-image-2.6-sunburst"
VALID_SIZES = ("1024x1024", "1536x1024", "1024x1536")
DEFAULT_SIZE = "1536x1024"  # landscape, valid on all current image models

# Token prices per 1M tokens (input, output), developers.openai.com/api/docs/pricing, 2026-12-26.
# gpt-image-1 is retired and kept only to read old log lines. Any other model fails closed.
# shortcut: input is $5 for text and $8 for pictures; all of it is counted at $8, so a cost is never
# too low. Split it by input_tokens_details once a real response has shown that field.
PRICE_PER_MTOK = {"gpt-image-1": (8.0, 32.0),
                  "gpt-image-2.6-sunburst": (8.0, 30.0), "gpt-image-2.6-flare": (8.0, 30.0)}
RETIRED_MODELS = {"gpt-image-1"}
MIN_TRACKABLE_USD = 1e-9  # engineering floor, not a price; avoids float underflow at cap totals


def require_priced_model(model: str) -> tuple[float, float]:
    """Return verified input/output prices or refuse the paid run before any call."""
    if model in RETIRED_MODELS:
        raise ValueError(f"PAID RUN BLOCKED: {model} is retired; no API call was made")
    price = PRICE_PER_MTOK.get(model)
    if price is None:
        raise ValueError(
            f"PAID RUN BLOCKED: verified numeric token price for {model} is DO NOT KNOW; "
            "no API call was made. Add an officially verified price and obtain Jason's approval first"
        )
    if any(isinstance(value, bool) or not isinstance(value, (int, float))
           or not math.isfinite(value) or value <= 0 for value in price):
        raise ValueError(f"PAID RUN BLOCKED: {model} has an invalid non-positive/non-finite price; no API call was made")
    return price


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


def picture_problem(data: bytes) -> str | None:
    """Why these bytes are not one whole PNG, or None if they are."""
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "the service did not send a PNG picture"
    at = 8
    while at + 12 <= len(data):
        length, kind = int.from_bytes(data[at:at + 4], "big"), data[at + 4:at + 8]
        at += 12 + length
        if kind == b"IEND" and at <= len(data):
            return None if readable_png(data) else "the picture is damaged"
    return "the picture is cut short"


def cost_from_usage(model: str, usage: dict) -> float | None:
    """USD from complete valid usage and a known price; None = DO NOT KNOW.

    Missing, partial, zero, negative, boolean, non-numeric, or non-finite token
    data is never converted into a free image.
    """
    price = PRICE_PER_MTOK.get(model)
    if not price:
        return None
    values = []
    for key in ("input_tokens", "output_tokens"):
        value = usage.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        value = float(value)
        if not math.isfinite(value) or value < 0:
            return None
        values.append(value)
    if not any(values):
        return None
    pin, pout = price
    result = (values[0] * pin + values[1] * pout) / 1_000_000
    return result if math.isfinite(result) and result >= MIN_TRACKABLE_USD else None


def estimated_image_cost(model: str, reserve_usd: float | None = None) -> float | None:
    """Return Jason's explicit numeric cap reserve, never an invented price.

    The reserve is durable in the ledger and is not represented as a provider
    quote or a proven upper bound. If actual cost exceeds it, the actual numeric
    cost becomes the cap charge and the run stops before another call.
    """
    del model  # retained in the signature for compatibility; no price is inferred
    if reserve_usd is None:
        return None
    if isinstance(reserve_usd, bool) or not isinstance(reserve_usd, (int, float)):
        raise ValueError("--estimate-per-image-usd must be a finite positive number")
    reserve = float(reserve_usd)
    if not math.isfinite(reserve) or reserve < MIN_TRACKABLE_USD:
        raise ValueError(f"--estimate-per-image-usd must be finite and at least {MIN_TRACKABLE_USD}")
    return reserve
