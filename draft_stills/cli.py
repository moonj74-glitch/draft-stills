"""CLI for Draft Stills. Signed: Vibe Computer Code.

Preview is default. Paid calls use a locked, write-ahead numeric ledger and fail
closed on unknown prices, unknown ledger rows, or a missing explicit cap reserve.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys
import socket
import stat
import unicodedata
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path

import transcriber as t  # installed shared dependency: approved-path rules
from .own_file import OwnFile, remove_known
from .resume_png import MAX_BYTES, readable_png

from .core import (DEFAULT_MODEL, DEFAULT_SIZE, GENERATIONS_URL, MIN_TRACKABLE_USD, PRICE_PER_MTOK, VALID_SIZES,
                   animation_handoff, build_edit_body, build_request_body, cost_from_usage, estimated_image_cost,
                   find_reference_images, image_prompts, load_shot_list, parse_image_response,
                   picture_problem,
                   require_priced_model, safe_filename)
from .ledger import (SharedLedgerError, append_ledger_row, month_ledger as read_month_ledger,
                     month_spend as ledger_month_spend, paid_ledger_lock, reserve_call, shared_cap,
                     shared_ledger_lock, shared_month)

KEY_ENV = "BACKGROUND_OPENAI_API_KEY"
DEFAULT_MONTHLY_CAP = 20.0
ESTIMATE_BASIS = "EXPLICIT_USER_CAP_RESERVE__NOT_PROVIDER_QUOTE__UPPER_BOUND_NOT_PROVEN"


def usage_log() -> Path:
    return Path(os.environ.get("CLAUDE_CREDIT_TOOLS_HOME") or Path.home() / ".claude-credit-tools") / "usage.jsonl"


def month_spend() -> float:
    return ledger_month_spend(usage_log())


def call_image_api(prompt: str, key: str, size: str, refs: list = None,
                   model: str = DEFAULT_MODEL, quality: str = "medium") -> tuple[bytes, dict]:
    if refs:
        url, ctype, body = build_edit_body(prompt, refs, size, model, quality)
    else:
        url, ctype = GENERATIONS_URL, "application/json"
        body = json.dumps(build_request_body(prompt, size, model, quality)).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=120) as res:
        return parse_image_response(json.loads(res.read().decode("utf-8")))


# The service's own names for a request it turned down before drawing anything.
TURNED_DOWN = {"billing_hard_limit_reached", "invalid_image_file", "invalid_image_format", "invalid_model", "invalid_size", "invalid_type",
               "invalid_value", "missing_required_parameter", "model_not_found", "unknown_parameter"}


def _nothing_made(exc: Exception) -> bool:
    """True only when the error proves that no picture was made, so nothing can have been charged."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 400:  # a picture can be refused after it was made, and that refusal is a 400 too
            try:
                return json.loads(exc.read())["error"]["code"] in TURNED_DOWN
            except Exception:
                return False
        return exc.code in (401, 403, 404, 429)
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, (socket.gaierror, ConnectionRefusedError))
    return isinstance(exc, (FileNotFoundError, PermissionError, IsADirectoryError))  # a reference picture, read before anything is sent


def _safe_error(exc: Exception, key: str) -> str:
    text = str(exc) or type(exc).__name__
    if key:
        text = text.replace(key, "[REDACTED]")
    return text[:1000]


def _call_row(*, intent_id: str, shot: object, model: str, size: str, quality: str,
              usage: dict, reserve: float, actual: float | None, cap_charge: float,
              refs: list, event: str, estimate_exceeded: bool = False,
              error_type: str | None = None) -> dict:
    known = actual is not None
    pin, pout = PRICE_PER_MTOK.get(model, (None, None))
    return {
        "time": dt.datetime.now().isoformat(timespec="seconds"),
        "program": "draft-stills", "item": f"shot {shot}", "event": event,
        "intent_id": intent_id, "model": model, "size": size, "quality": quality,
        "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "input_price_per_mtok": pin, "output_price_per_mtok": pout,
        "cost_usd": actual if known else None,
        "estimated_cost_usd": reserve, "cap_charge_usd": cap_charge,
        "cost_status": ("pending__call_intent" if event == "image_call_intent" else
                        "no_charge__call_not_made" if event == "image_call_not_made" else
                        "actual__price_known" if known else "unknown_actual__reserve_only"),
        "cost_basis": ("WRITE-AHEAD RESERVE; completion required" if event == "image_call_intent" else
                       "NO PICTURE WAS MADE; nothing charged" if event == "image_call_not_made" else
                       "usage tokens x recorded model price" if known else
                       "ACTUAL COST DO NOT KNOW; numeric reserve charged; reconciliation required"),
        "estimate_exceeded": bool(estimate_exceeded), "error_type": error_type,
        "endpoint": "images/edits" if refs else "images/generations",
    }


def _append_call_row(**facts) -> None:
    """Write a call's outcome, so that no other program reads or writes the shared log at the same moment."""
    with shared_ledger_lock(usage_log()):
        append_ledger_row(usage_log(), _call_row(**facts))


def _shared_report() -> dict:
    """The month all programs share, for the preview. Reads only; a problem is reported, not raised."""
    try:
        return {"shared_month_counted_usd": shared_month(usage_log()), "shared_monthly_cap_usd": shared_cap(usage_log()),
                "shared_month_status": "ok"}
    except SharedLedgerError as exc:
        return {"shared_month_counted_usd": None, "shared_monthly_cap_usd": None, "shared_month_status": str(exc)}


def _move_new(source: Path | OwnFile, path: Path) -> None:
    """Give a finished file its name in one step, never replacing a file that is already there."""
    if not isinstance(source, Path):
        source.give(path)
    else:
        with OwnFile.adopt(source) as own:
            own.named = True  # if it can't move, it stays as it is
            own.give(path)


def _temp_for(path: Path) -> OwnFile:
    """An empty file beside path for its bytes. Made before a paid call, so a folder that can't take it costs nothing."""
    return OwnFile(path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp"))


def _ordered(temp: OwnFile) -> None:
    """From now on a picture may have been paid for, so even an empty file stops a second order, whatever happens next."""
    if not temp.place.name.endswith(".unusable.tmp"):
        temp.give(temp.place.with_name(temp.place.name[:-4] + ".unusable.tmp"))


def _exclusive_bytes(path: Path, data: bytes, paid: bool = True, temp: OwnFile | None = None) -> None:
    """Publish complete bytes in one step; never expose a partial destination or replace a file.

    paid: when the picture can't be finished or can't take its name, keep what was written as .tmp and say so. Its
    ending stops a later run from paying for this shot again unseen.
    """
    temp = temp or _temp_for(path)
    keep = False
    try:
        temp.write(data)
        _move_new(temp, path)
        keep = True
    except BaseException as exc:
        keep = paid
        if paid and not temp.there():  # someone put another file in its place: the picture gets a new one
            temp.close()
            temp = _temp_for(path)
            _ordered(temp)
            temp.write(data)
        if not isinstance(exc, OSError):  # Ctrl-C, or no memory left: keep what there is and let it stop the run
            raise
        if keep and not temp.size():  # not one byte could be written: the name alone must stop a second order
            _ordered(temp)
            raise OSError(f"{exc}; nothing of the paid picture could be saved. {temp.place.name} stops a second order") from exc
        if keep:
            raise OSError(f"{exc}; the paid picture is kept as {temp.place.name}") from exc
        raise
    finally:
        if not keep:
            temp.drop()
        else:
            temp.close()


def _keep_old_manifest(path: Path) -> None:
    """An earlier run's record is kept beside the new one as run-manifest-1.json, -2 ..."""
    if path.exists():
        number = 1
        while (kept := path.with_name(f"{path.stem}-{number}{path.suffix}")).exists():
            number += 1
        _move_new(path, kept)


def _write_manifest(path: Path, data: bytes) -> None:
    _keep_old_manifest(path)
    _exclusive_bytes(path, data, paid=False)


def _prompt_mark(prompt: dict) -> str:
    return hashlib.sha256(prompt["prompt"].encode("utf-8", "surrogatepass")).hexdigest()


def _write_plan(out_dir: Path, shotlist: Path, title: str | None, prompts: list) -> tuple[Callable[[], None], list]:
    """Before any call: which song, shots and descriptions the pictures of this run are for. It goes when the full record
    is there. When that one can't be written, or the run is stopped, this one still says what the pictures are."""
    rows = [{"file": _filename(pr), "shot": pr["shot"], "prompt_sha256": _prompt_mark(pr)}
            for pr in prompts if not (out_dir / _filename(pr)).exists()]
    path = out_dir / f"run-manifest-started-{uuid.uuid4().hex[:8]}.json"
    data = json.dumps({
        "generated": dt.datetime.now().isoformat(timespec="microseconds"), "state": "STARTED__NO_FULL_RECORD_YET",
        "shotlist": str(shotlist), "song_title": title, "generated_files": [], "saved": [], "skipped_existing": [],
        "failed": [], "ordered": rows}, indent=2).encode("utf-8")
    plan = OwnFile(path)
    try:
        plan.write(data)  # complete and on the disk before anything is ordered
    except BaseException:
        plan.drop()
        raise
    known = os.fstat(plan.fd)
    plan.close()  # others may read it while the pictures are made
    return lambda: remove_known(path, known), rows


def _rows(out_dir: Path, old: dict) -> list[dict]:
    """What one record says was ordered, as far as it is really there."""
    rows = old.get("ordered")
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("file"), str) and "shot" in row
            and (out_dir / row["file"]).exists()] if isinstance(rows, list) else []


def _descriptions(out_dir: Path) -> dict:
    """File name -> the mark of the description it was last ordered with. Records from before this was written have none."""
    found = []
    for path in out_dir.glob("run-manifest*.json"):
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            found.append((str(old["generated"]), _rows(out_dir, old)))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return {row["file"]: row.get("prompt_sha256") for _, rows in sorted(found, key=lambda f: f[0]) for row in rows}


def _made_for(out_dir: Path) -> dict:
    """File name -> the shot it was made for, from the records of earlier runs."""
    made = {}
    for path in out_dir.glob("run-manifest*.json"):
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            made.update({row["file"]: str(row["shot"]) for row in _rows(out_dir, old)})
            if len(old["generated_files"]) == len(old["saved"]):
                made.update(zip(old["generated_files"], map(str, old["saved"])))
        except (OSError, ValueError, KeyError, TypeError):
            pass  # no record: the name alone decides, as before
    return made


def _same(one: object, other: object) -> bool:
    return unicodedata.normalize("NFC", str(one)) == unicodedata.normalize("NFC", str(other))


def _other_song(out_dir: Path, title: str | None, shotlist: Path) -> str | None:
    """The song this folder already holds pictures for, when it is another one. Shot 1 of two songs has the same file name."""
    for path in out_dir.glob("run-manifest*.json"):
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            if (old["generated_files"] or old["skipped_existing"] or _rows(out_dir, old)) and old["song_title"] != title and (
                    old["song_title"] and title or old["shotlist"] != str(shotlist)):  # a title added later is no other song
                return str(old["song_title"] or old["shotlist"])
        except (OSError, ValueError, KeyError, TypeError):
            pass  # no record, or one from before the title was written down
    return None


def _filename(prompt: dict) -> str:
    return safe_filename(prompt["shot"], prompt["source_index"])


def _existing_candidate(out_dir: Path, prompt: dict) -> tuple[Path | None, str | None]:
    """Find safe stable/legacy names; ambiguity stops rather than misattributes or re-pays."""
    planned = out_dir / _filename(prompt)
    try:
        info = planned.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        return planned, f"{planned.name} needs a look: could not check the file"
    else:
        try:
            if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_BYTES:
                with planned.open("rb") as picture:
                    if readable_png(picture.read(MAX_BYTES + 1)):
                        return planned, None
        except OSError:
            return planned, f"{planned.name} needs a look: could not read the file"
        return planned, f"{planned.name} needs a look: could not verify a complete PNG"
    safe = safe_filename(prompt["shot"], 0)
    stem = safe.split("_", 1)[1][:-4]
    # A kill can leave a complete temp before the hard link. Never ignore it and
    # pay again; preserve it for manual comparison/recovery.
    temp_pattern = re.compile(r"^\d+_" + re.escape(stem) + r"\.png\..+\.tmp$", re.IGNORECASE)
    # An empty one was only made to prove the folder takes the name, unless it is marked as an answer already paid for.
    temps = sorted(path for path in out_dir.iterdir() if path.is_file() and temp_pattern.match(path.name)
                   and (path.stat().st_size or path.name.endswith(".unusable.tmp")))
    if temps:
        return temps[0], f"interrupted image temp exists for shot {prompt['shot']}: {temps[0].name}; manual review required"
    pattern = re.compile(r"^\d+_" + re.escape(stem) + r"\.png$", re.IGNORECASE)
    hits = sorted(path for path in out_dir.iterdir() if path.is_file() and pattern.match(path.name))
    if len(hits) > 1:
        return hits[0], f"multiple existing candidates for shot {prompt['shot']}; manual review required"
    # Exact stable names returned above resume automatically. Any fuzzy legacy
    # hit needs human identity review: sanitized stems and mixed JSON types can
    # collide, so auto-skipping could misattribute one shot as another.
    if hits:
        return hits[0], f"possible sanitized-stem collision or shifted legacy filename for shot {prompt['shot']!r}; manual review required"
    return None, None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="draft-stills", description=__doc__, allow_abbrev=False)  # only a whole --run may spend
    p.add_argument("--shotlist", required=True)
    p.add_argument("--output", required=True, help="NEW output folder for candidate stills")
    p.add_argument("--only", nargs="+", help="only these shot numbers")
    p.add_argument("--size", default=DEFAULT_SIZE, choices=list(VALID_SIZES))
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--quality", default="medium", choices=["low", "medium", "high", "auto"])
    p.add_argument("--monthly-cap", type=float, default=DEFAULT_MONTHLY_CAP)
    p.add_argument("--estimate-per-image-usd", type=float, default=None,
                   help="Jason's explicit numeric cap reserve per image; required for --run")
    p.add_argument("--run", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--reference", help="folder of existing storyboard reference images")
    a = p.parse_args(argv)
    if not math.isfinite(a.monthly_cap) or a.monthly_cap <= 0:
        t.fail("--monthly-cap must be a finite positive number")

    shot_path = t.approved(a.shotlist, exists=True)
    out_dir = t.approved(a.output, exists=False, folder=True, allow_job=True)
    shot_list = load_shot_list(shot_path)
    prompts = image_prompts(shot_list)
    for source_index, prompt in enumerate(prompts, 1):
        prompt["source_index"] = source_index  # stable before --only filtering
    refs = (find_reference_images(t.approved(a.reference, exists=True, folder=True), shot_list.get("song_title"))
            if a.reference else [])
    if a.reference and not refs:
        t.fail("The reference folder has no PNG, JPG or WEBP pictures. Leave --reference off to make stills without one.")
    if a.only:
        wanted = {str(x) for x in a.only}
        unknown = sorted(wanted - {str(pr["shot"]) for pr in prompts})
        if unknown:
            t.fail("--only: no still to make for shot " + ", ".join(unknown) + " (not in the list, a lip-sync shot, or no image prompt)")
        prompts = [pr for pr in prompts if str(pr["shot"]) in wanted]
    if not prompts:
        t.fail("No usable image prompts in that shot list.")

    reserve = estimated_image_cost(a.model, a.estimate_per_image_usd)
    try:
        ledger = read_month_ledger(usage_log())
        ledger_error = None
    except SharedLedgerError as exc:  # unreadable/overflow log: report unknown, never crash
        ledger = None
        ledger_error = str(exc)
    lv = lambda key: ledger[key] if ledger is not None else None
    report = {
        "mode": "preview" if not a.run else "run", "shots": len(prompts),
        "reference_images": len(refs), "reference_files": [ref.name for ref in refs], "api_calls": 0,
        "planned_api_calls": len(prompts) if a.run else 0,
        "month_spent_usd": (lv("actual_spend_usd") if not (lv("unknown_actual_entries")
                             or lv("prior_unknown_actual_entries")) else None),
        "month_verified_actual_usd": lv("actual_spend_usd"),
        "month_prior_unresolved_entries": lv("prior_unresolved_entries"),
        "month_prior_unresolved_cap_charge_usd": lv("prior_unresolved_cap_charge_usd"),
        "month_estimated_usd": lv("estimated_spend_usd"),
        "month_cap_charge_usd": lv("cap_charge_usd"), "monthly_cap_usd": a.monthly_cap,
        "ledger_status": lv("status") if ledger is not None else ledger_error,
        **_shared_report(),
        "ledger_unknown_cap_entries": lv("unknown_cap_entries"),
        "ledger_unknown_actual_entries": lv("unknown_actual_entries"),
        "ledger_unreadable_entries": lv("unreadable_entries"),
        "estimated_cost_per_image_usd": reserve,
        "planned_estimated_spend_usd": reserve * len(prompts) if reserve is not None else None,
        "estimate_basis": ESTIMATE_BASIS if reserve is not None else "DO_NOT_KNOW__NO_NUMERIC_RESERVE_SUPPLIED",
        "plan": [{"shot": pr["shot"], "kind": pr["kind"], "file": _filename(pr),
                  "prompt": pr["prompt"], "end_frame_prompt": pr["end_frame_prompt"],
                  "motion_prompt": pr["motion_prompt"], "end_frame_status": pr["end_frame_status"]}
                 for pr in prompts],
        "animation_handoff": animation_handoff(shot_list),
        "animation_handoff_note": "START FRAMES ONLY; end frames are not generated or sent; later animation approval required.",
        "note": "Candidates only; nothing is approved or used automatically.",
    }
    if a.json:
        print(json.dumps(report))
    else:
        print(json.dumps({k: v for k, v in report.items() if k != "plan"}, indent=2))
        for item in report["plan"]:
            print(f"  shot {item['shot']} ({item['kind']}) -> {item['file']}")
    if not a.run:
        return 0

    # Initial gates create no output folder and make no provider call.
    if ledger is None or ledger["status"] != "ok":
        t.fail(f"PAID RUN BLOCKED: ledger reconciliation required ({ledger_error or ledger}); no API call was made")
    try:
        require_priced_model(a.model)
    except ValueError as exc:
        t.fail(str(exc))
    if reserve is None:
        t.fail("PAID RUN BLOCKED: --estimate-per-image-usd is required; no API call was made")
    if ledger is not None and ledger["cap_charge_usd"] >= a.monthly_cap:
        t.fail(f"Monthly cap ${a.monthly_cap:.2f} already reached (${ledger['cap_charge_usd']:.2f} charged).")
    key = os.environ.get(KEY_ENV, "").strip()
    if not key:
        t.fail(f"{KEY_ENV} is not set in this shell.")

    with paid_ledger_lock(usage_log()):
        # Re-read after acquiring the lock; another draft-stills run may have appended.
        try:
            ledger = read_month_ledger(usage_log())
        except SharedLedgerError as exc:
            t.fail(f"PAID RUN BLOCKED after ledger lock: {exc}; no API call was made")
        if ledger["status"] != "ok" or ledger["cap_charge_usd"] >= a.monthly_cap:
            t.fail(f"PAID RUN BLOCKED after ledger lock: {ledger}; no API call was made")
        out_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = out_dir / "run-manifest.json"
        opening_cap = ledger["cap_charge_usd"]
        spent = opening_cap
        run_actual = 0.0
        run_estimated = 0.0
        run_cap_charge = 0.0
        api_calls = 0
        unpriced_api_calls = 0
        completion_failures = 0
        saved, skipped, failed = [], [], []
        made_for = _made_for(out_dir)
        other_song = _other_song(out_dir, shot_list.get("song_title"), shot_path)
        if other_song:
            failed.append({"shot": None, "error": f"this folder already holds pictures for {other_song}; choose another --output. No picture was ordered"})
        descriptions = _descriptions(out_dir)
        try:
            remove_plan, ordered = _write_plan(out_dir, shot_path, shot_list.get("song_title"), [] if other_song else prompts)
        except OSError as exc:
            raise OSError(f"The folder can't keep a record of this run, so no picture was ordered: {exc}") from exc
        _keep_old_manifest(manifest_path)  # before any call: a run that is stopped must not leave an older success as the newest record

        for pr in [] if other_song else prompts:
            existing, asset_error = _existing_candidate(out_dir, pr)
            if asset_error:
                failed.append({"shot": pr["shot"], "error": asset_error})
                if existing == out_dir / _filename(pr):
                    continue  # Hold only this shot; retain legacy ambiguity stops.
                break
            if existing is not None:
                other = made_for.get(existing.name)
                if other is None and not _same(existing.stem.split("_", 1)[1], pr["shot"]):  # "A B" and "A/B" share a file name
                    failed.append({"shot": pr["shot"], "error": f"{existing.name} needs a look: no record says which shot it was made for; no picture was ordered"})
                    continue
                if other is not None and not _same(other, pr["shot"]):
                    failed.append({"shot": pr["shot"], "error": f"{existing.name} was made for shot {other!r}; no picture was ordered"})
                    continue
                mark = descriptions.get(existing.name)
                if mark and mark != _prompt_mark(pr):  # the list was renumbered, or the scene rewritten, since
                    failed.append({"shot": pr["shot"], "error": f"{existing.name} was made from another description; use a new folder, or move "
                                                                "it away to have a new one made. No picture was ordered"})
                    continue
                skipped.append(pr["shot"])
                continue
            earlier = [name for name, shot in made_for.items() if _same(shot, pr["shot"]) and (out_dir / name).exists()]
            if earlier:
                failed.append({"shot": pr["shot"], "error": f"{earlier[0]} was already made for this shot under an older name; no picture was ordered"})
                continue
            dest = out_dir / _filename(pr)
            intent_id = uuid.uuid4().hex
            try:
                temp = _temp_for(dest)
            except OSError as exc:
                failed.append({"shot": pr["shot"], "error": f"the picture could not be saved in this folder; no API call: {_safe_error(exc, key)}"})
                break
            try:
                refused = reserve_call(usage_log(), _call_row(
                    intent_id=intent_id, shot=pr["shot"], model=a.model, size=a.size,
                    quality=a.quality, usage={}, reserve=reserve, actual=None,
                    cap_charge=reserve, refs=refs, event="image_call_intent",
                ), monthly_cap=a.monthly_cap, append=append_ledger_row)
            except (OSError, ValueError) as exc:
                temp.drop()
                failed.append({"shot": pr["shot"], "intent_id": intent_id,
                               "error": f"could not fsync call intent; no API call: {_safe_error(exc, key)}"})
                break
            if refused:
                temp.drop()
                failed.append({"shot": pr["shot"], "error": refused})
                break

            try:
                _ordered(temp)
            except OSError:
                pass  # the line in the spending record still stops the next run
            api_calls += 1
            run_estimated += reserve
            prompt = pr["prompt"]
            if refs:
                prompt += " Match the attached reference image(s) in style, palette, framing and character design."
            try:
                png, usage = call_image_api(prompt, key, a.size, refs, a.model, a.quality)
            except BaseException as exc:
                try:
                    temp.drop()
                except OSError:
                    pass  # held by another program; what the call cost is still written down below
                if not isinstance(exc, Exception):  # Ctrl-C: the intent row already holds the possible charge
                    raise
                free = _nothing_made(exc)
                if free:
                    run_estimated -= reserve
                else:
                    unpriced_api_calls += 1
                    run_cap_charge += reserve
                    spent += reserve
                completion_error = None
                try:
                    _append_call_row(
                        intent_id=intent_id, shot=pr["shot"], model=a.model, size=a.size,
                        quality=a.quality, usage={}, reserve=reserve, actual=None,
                        cap_charge=MIN_TRACKABLE_USD if free else reserve, refs=refs, event="image_call_not_made" if free else "image_call_failed",
                        error_type=type(exc).__name__,
                    )
                except (OSError, ValueError) as ledger_exc:
                    completion_failures += 1
                    completion_error = _safe_error(ledger_exc, key)
                message = _safe_error(exc, key)
                failed.append({"shot": pr["shot"], "intent_id": intent_id,
                               "error": message + ("; no picture was made and nothing was charged; stopping" if free else
                                                   "; actual cost unknown; stopping") +
                                         (f"; completion append failed: {completion_error}" if completion_error else "")})
                break

            actual = cost_from_usage(a.model, usage)
            estimate_exceeded = actual is not None and actual > reserve
            cap_charge = max(reserve, actual) if actual is not None else reserve
            if actual is not None:
                run_actual += actual
            else:
                unpriced_api_calls += 1
            run_cap_charge += cap_charge
            spent += cap_charge
            output_error = None
            problem = picture_problem(png)
            try:
                if problem:
                    # It was paid for, so keep it; the .tmp ending stops a later run from paying for this shot again unseen
                    _exclusive_bytes(dest.with_name(dest.name + ".unusable.tmp"), png, temp=temp)
                    output_error = f"{problem}; what it sent is kept as {dest.name}.unusable.tmp"
                else:
                    _exclusive_bytes(dest, png, temp=temp)
            except OSError as exc:
                output_error = _safe_error(exc, key)
            if not output_error:
                saved.append(pr["shot"])

            completion_error = None
            try:
                _append_call_row(
                    intent_id=intent_id, shot=pr["shot"], model=a.model, size=a.size,
                    quality=a.quality, usage=usage, reserve=reserve, actual=actual,
                    cap_charge=cap_charge, refs=refs,
                    event="image_generated_output_failed" if output_error else "image_generated",
                    estimate_exceeded=estimate_exceeded,
                    error_type=("UnusablePicture" if problem else "OSError") if output_error else None,
                )
            except (OSError, ValueError) as ledger_exc:
                completion_failures += 1
                completion_error = _safe_error(ledger_exc, key)

            if output_error or completion_error or actual is None or estimate_exceeded:
                reasons = []
                if output_error:
                    reasons.append(output_error)
                if completion_error:
                    reasons.append("completion append failed: " + completion_error)
                if actual is None:
                    reasons.append("actual cost DO NOT KNOW from model price/usage")
                if estimate_exceeded:
                    reasons.append(f"actual cost ${actual:.6f} exceeded reserve ${reserve:.6f}; actual charged")
                failed.append({"shot": pr["shot"], "intent_id": intent_id, "error": "; ".join(reasons) + "; stopping"})
                break

        try:
            closing = read_month_ledger(usage_log())
            closing_error = None
        except SharedLedgerError as exc:  # still write the receipt; just mark the month unknown
            closing = None
            closing_error = str(exc)
        shared = _shared_report()
        manifest = {
            "generated": dt.datetime.now().isoformat(timespec="microseconds"), "model": a.model,
            "size": a.size, "quality": a.quality, "shotlist": str(shot_path), "song_title": shot_list.get("song_title"),
            "reference_images": len(refs), "monthly_cap_usd": a.monthly_cap,
            "api_calls": api_calls, "unpriced_api_calls": unpriced_api_calls,
            "ledger_completion_failures": completion_failures,
            "actual_spend_usd": run_actual if not (unpriced_api_calls or completion_failures) else None,
            "verified_actual_spend_usd": run_actual,
            "estimated_spend_usd": run_estimated,
            "cap_charge_usd": run_cap_charge, "estimated_cost_per_image_usd": reserve,
            "estimate_basis": ESTIMATE_BASIS,
            "month_opening_cap_charge_usd": opening_cap,
            "month_closing_cap_charge_usd": (closing["cap_charge_usd"] if not closing["unknown_cap_entries"] else None) if closing is not None else None,
            "month_closing_known_cap_charge_usd": closing["cap_charge_usd"] if closing is not None else None,
            "ledger_status_after": closing["status"] if closing is not None else closing_error,
            "ledger_closing_error": closing_error,
            "shared_month_closing_counted_usd": shared["shared_month_counted_usd"],
            "shared_month_closing_status": shared["shared_month_status"],
            "ordered": [row for row in ordered if row["shot"] in saved],
            "generated_files": [_filename(pr) for pr in prompts if pr["shot"] in saved],
            "saved": saved, "skipped_existing": skipped, "failed": failed,
            "animation_handoff": animation_handoff(shot_list),
            "animation_handoff_note": "START FRAMES ONLY; end frames are not generated or sent; later animation approval required.",
            "note": "Candidates only; nothing is approved or used automatically.",
        }
        _write_manifest(manifest_path, json.dumps(manifest, indent=2).encode("utf-8"))
        try:
            remove_plan()  # the full record says all of it now
        except OSError:
            pass
        print(json.dumps({**manifest, "output": str(out_dir)}))
        return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
