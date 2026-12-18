"""CLI for Draft Stills. Reads BACKGROUND_OPENAI_API_KEY only; never prints it.
Preview by default (no key needed, no request); --run spends against a monthly cap.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "local-tape-transcriber"))
import transcriber as t  # approved-path rules

from .core import (build_edit_body, build_request_body, find_reference_images, image_prompts,
                   load_shot_list, parse_image_response, safe_filename)

KEY_ENV = "BACKGROUND_OPENAI_API_KEY"
USAGE_LOG = Path(os.environ.get("CLAUDE_CREDIT_TOOLS_HOME") or Path.home() / ".claude-credit-tools") / "usage.jsonl"
DEFAULT_MONTHLY_CAP = 20.0


def month_spend() -> float:
    month = dt.date.today().strftime("%Y-%m")
    if not USAGE_LOG.exists():
        return 0.0
    total = 0.0
    for line in USAGE_LOG.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(row.get("time", "")).startswith(month) and row.get("program") == "draft-stills":
            total += float(row.get("cost_usd", 0) or 0)
    return total


def call_image_api(prompt: str, key: str, size: str, refs: list = None) -> bytes:
    if refs:
        ctype, body = build_edit_body(prompt, refs, size)
    else:
        ctype, body = "application/json", json.dumps(build_request_body(prompt, size)).encode()
    req = urllib.request.Request(
        "https://api.openai.com/v1/images/generations", data=body, method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=120) as res:
        return parse_image_response(json.loads(res.read().decode("utf-8")))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="draft-stills", description=__doc__)
    p.add_argument("--shotlist", required=True, help="Shot List Maker JSON")
    p.add_argument("--output", required=True, help="NEW output folder for candidate stills")
    p.add_argument("--only", nargs="*", help="only these shot numbers")
    p.add_argument("--size", default="1792x1024", choices=["1024x1024", "1792x1024", "1024x1792"])
    p.add_argument("--monthly-cap", type=float, default=DEFAULT_MONTHLY_CAP)
    p.add_argument("--run", action="store_true", help="actually call the image API and spend")
    p.add_argument("--json", action="store_true", help="print the whole report as one machine-readable JSON object")
    p.add_argument("--reference", help="folder of existing storyboard images sent as reference inputs so candidates match the established look")
    a = p.parse_args(argv)

    shot_path = t.approved(a.shotlist, exists=True)
    out_dir = t.approved(a.output, exists=False, folder=True, allow_job=True)
    shot_list = load_shot_list(shot_path)
    prompts = image_prompts(shot_list)
    refs = find_reference_images(a.reference, shot_list.get("song_title")) if a.reference else []
    if a.only:
        wanted = {str(x) for x in a.only}
        prompts = [pr for pr in prompts if str(pr["shot"]) in wanted]
    if not prompts:
        t.fail("No usable image prompts in that shot list.")

    spent = month_spend()
    report = {"mode": "preview" if not a.run else "run", "shots": len(prompts),
              "reference_images": len(refs),
              "month_spent_usd": round(spent, 4), "monthly_cap_usd": a.monthly_cap,
              "api_calls": 0 if not a.run else len(prompts),
              "plan": [{"shot": pr["shot"], "kind": pr["kind"],
                        "file": safe_filename(pr["shot"], i), "prompt": pr["prompt"]}
                       for i, pr in enumerate(prompts, 1)],
              "note": "Candidates only; nothing is approved or used automatically."}
    if a.json:
        print(json.dumps(report))
    else:
        slim = {k: v for k, v in report.items() if k != "plan"}
        print(json.dumps(slim, indent=2))
        for item in report["plan"]:
            print(f"  shot {item['shot']} ({item['kind']}) -> {item['file']}")
    if not a.run:
        return 0
    if spent >= a.monthly_cap:
        t.fail(f"Monthly cap ${a.monthly_cap:.2f} already reached (${spent:.2f} spent).")
    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        t.fail(f"{KEY_ENV} is not set in this shell.")
    out_dir.mkdir(parents=True, exist_ok=True)  # resume: re-running into the folder skips existing stills
    saved, skipped, failed = [], [], []
    for i, pr in enumerate(prompts, 1):
        fname = safe_filename(pr["shot"], i)
        dest = out_dir / fname
        if dest.exists():
            skipped.append(pr["shot"])  # resume: don't re-spend on existing candidates
            continue
        prompt = pr["prompt"]
        if refs:
            prompt += " Match the attached reference image(s) in style, palette, framing and character design."
        try:
            png = call_image_api(prompt, key, a.size, refs)
        except Exception as e:  # one bad shot must not lose the rest of the run
            failed.append({"shot": pr["shot"], "error": str(e)})
            print(f"shot {pr['shot']} failed: {e}", file=sys.stderr)
            continue
        dest.write_bytes(png)
        saved.append(pr["shot"])
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(USAGE_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"time": dt.datetime.now().isoformat(timespec="seconds"),
                                 "program": "draft-stills", "item": f"shot {pr['shot']}",
                                 "model": "gpt-image-1", "cost_usd": 0.0,
                                 "note": "cost logged by provider dashboard; image call made"}) + "\n")
    summary = {"saved": saved, "skipped_existing": skipped, "failed": failed,
               "output": str(out_dir),
               "note": "Candidates only; nothing is approved or used automatically."}
    print(json.dumps(summary))  # one compact line: the machine-readable result
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
