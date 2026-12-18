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


def build_request_body(prompt: str, size: str = "1792x1024") -> dict:
    return {"model": "gpt-image-1", "prompt": prompt, "size": size, "n": 1, "output_format": "png"}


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


def build_edit_body(prompt: str, refs: list, size: str = "1792x1024") -> tuple[str, bytes]:
    """Multipart/form-data edit request: gpt-image-1 with reference images.

    Returns (content_type, body). Pure function - tests need no network.
    """
    boundary = "----vibe-draft-stills-boundary"
    parts = []
    for field, value in (("model", "gpt-image-1"), ("prompt", prompt),
                         ("size", size), ("n", "1"), ("output_format", "png")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode())
    for p in refs:
        mt = IMAGE_EXTS[p.suffix.lower()]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image[]"; filename="{p.name}"\r\n'
                     f'Content-Type: {mt}\r\n\r\n'.encode() + p.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def parse_image_response(payload: dict) -> bytes:
    """Extract PNG bytes from an images API response (b64_json or url)."""
    import base64
    data = payload.get("data") or []
    if not data:
        raise ValueError("image API returned no data")
    item = data[0]
    if item.get("b64_json"):
        return base64.b64decode(item["b64_json"])
    raise ValueError("image API returned a URL, not inline bytes; refusing to fetch it here")
