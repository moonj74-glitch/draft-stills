# Draft Stills

Signed: **Vibe Computer Code**, the coding seat on Jason Moon's PC.

Turns a Shot List Maker JSON's `image_prompt` values into **candidate start-frame**
stills using the OpenAI image API (`BACKGROUND_OPENAI_API_KEY` only — never
`OPENAI_API_KEY`, never printed, never written to a file). Preview is the default and
needs no key; `--run` spends money and also requires Jason's explicit separate yes.

Safeguards: candidates only (never auto-approved), existing candidate files are skipped,
lip-sync shots are skipped, monthly cap checks occur before every call, reference images
use `/v1/images/edits`, and image results are accepted only as inline bytes—not fetched
from outside URLs.

## Install and use

From this repo root, with `local-tape-transcriber` checked out beside it:

```
py -m pip install -r requirements.txt
```

This installs both private local packages; nothing is published to a package index.
The shared `transcriber` module is an installed dependency, not a sibling `sys.path`
hack. Its `LOCAL_TAPE_TRANSCRIBER_ROOT`, `LOCAL_TAPE_TRANSCRIBER_MODEL`, and
`LOCAL_TAPE_TRANSCRIBER_FFMPEG_BIN` overrides are documented in the shared README.

```
draft-stills --shotlist 'C:\...\Song - Shot List.json' --output 'C:\...\Draft Stills'                 # preview
draft-stills ... --model 'gpt-image-2.6-flare' --quality 'high'                                     # preview flags
draft-stills ... --only 3 5 7                                                                       # selected shots
draft-stills ... --run --estimate-per-image-usd 0.25                                                 # syntax example only
```

The last line is **not a price quote, an upper-bound claim, or authorization to spend**.
A real paid command needs Jason's approved numeric reserve in place of the example value,
a verified model price, a reconciled ledger, and his explicit yes for that exact run.

Paths must be absolute local paths on `C:\` outside OneDrive. New output folders are the
normal route; resume mode skips existing candidate images. Each run writes `run-manifest.json`; an earlier
run's record is kept as `run-manifest-1.json`, `-2` and so on.
Before the first order it writes `run-manifest-started-….json` with the song, the shots and a mark of each description,
and removes it when the full record is there. So a stopped run, or a record that could not be written, never leaves a
picture nobody can place. A picture whose shot now has another description is not used again: take a new folder, or move
the picture away to have a new one made. From the order until the picture has its name, a file ending in
`.unusable.tmp` stops a second order for that shot.

Refused before anything is spent: a shot list that is damaged, or has a shot without a number or two shots with the
same number; `--only` with no numbers or with one that has no still to make; and a `--reference` folder without
pictures. What the service sends back is only saved as a candidate if it is one whole PNG. Anything else is kept as
`....png.unusable.tmp`, the run stops, and a later run won't pay for that shot again until you've looked at it.

## Model, quality, size, and cap flags

| Flag | Current behavior |
|---|---|
| `--model` | Default `gpt-image-2.6-sunburst`; `gpt-image-2.6-flare` is the faster one at the same price. The value is sent to the API. A paid call is refused if the model is retired or its numeric token price is not present and verified in `draft_stills/core.py`. |
| `--quality` | `low`, `medium`, `high`, or `auto`; default `medium`. Sent in both generation and edit requests. |
| `--size` | `1024x1024`, `1536x1024` (default), or `1024x1536`. |
| `--estimate-per-image-usd` | Jason's explicit positive numeric cap reserve per image. Required for `--run`; optional in preview. It is not a provider quote or proven upper bound. |
| `--monthly-cap` | Default `$20`. The durable numeric cap charge plus the next image's reserve must not exceed it. |
| `--reference` | Existing storyboard images sent as multipart reference inputs to `/v1/images/edits`. |

## `end_frame_prompt` — explicit animation handoff, not silent loss

Draft-stills generates **start-frame candidates only**. It does not send
`end_frame_prompt` to the image API and does not generate an end frame; a second image
would be another spend requiring its own estimate and Jason's approval.

The value is not silently discarded by the pipeline. `C:\Users\jason\api-programs\pipeline-bridges\pipeline_bridges\timeline.py`
copies each shot's `end_frame_prompt` and `motion_prompt` into `animation_timeline.json`
at `shots[].end_frame_prompt` and `shots[].motion_prompt` for the later animation handoff.
Until that separately approved handoff creates an end frame, `shots[].end_frame_status` is
**`NOT_GENERATED__ANIMATION_HANDOFF_REQUIRED`**. Draft-stills' own preview plan rows carry
`end_frame_prompt`, `motion_prompt`, and `end_frame_status` alongside the start-frame prompt.
A top-level `animation_handoff` inventory in both preview output and `run-manifest.json` covers
**every shot**, including skipped and lip-sync shots. Only the start-frame `image_prompt` is sent
to the image API; end/motion values are metadata for a later, separately approved animation step.
Pipeline-bridges verifies these inventories against the current shotlist and fails closed on missing
or stale handoff data.

## Durable spending ledger and fail-closed gates

The append-only JSONL ledger defaults to
`C:\Users\jason\.claude-credit-tools\usage.jsonl` (or `usage.jsonl` under
`CLAUDE_CREDIT_TOOLS_HOME` when that override is set). Earlier rows are never rewritten
to make a cap pass. New draft-stills rows carry separate numeric fields:

- `cost_usd`: verified actual cost, or `null` when actual cost is **DO NOT KNOW**;
  report-level actual totals are also `null` when unknown entries exist, while a separate
  `verified_actual_spend_usd` / `month_verified_actual_usd` shows only the verified subset;
- `estimated_cost_usd`: the explicit numeric reserve used for that call;
- `cap_charge_usd`: the numeric amount carried into later cap checks—the higher of
  reserve and verified actual cost.

For read-only legacy reconciliation, an old row without `estimated_cost_usd` is assigned a
numeric estimate only when `cost_basis` exactly matches `ESTIMATE $… (model price DO NOT
KNOW…)`; ambiguous text and historical zero/unknown costs remain unresolved. This never
rewrites the log or turns an estimate into a verified actual.

Every call first fsyncs an `image_call_intent` row with a unique `intent_id` and positive
reserve. Its completion row supersedes that intent. A crash between call and completion
therefore leaves a blocking reserve/unknown actual rather than an invisible spend. A
Draft-Stills-only lock keeps a second paid run from starting.

The month is shared with Shot List Maker and Sync Pitch Kit, which write to the same log. Before
each image, Draft Stills takes the same short lock they use (`usage.jsonl.lock`), counts every
program's logged spending and what the others have set aside for calls in progress
(`usage.jsonl.reserved.json`), and writes its intent row before letting go. Both its own cap and
the shared one (`monthly_cap_usd` under `[common]` in the `config.toml` beside the log, or $150)
must have room. The others count the intent row at its reserve. A line, reservation file or config
that can't be read, or a config that points the others at a different log, stops the paid run. A run's
`run-manifest.json` also says what all the programs had spent when it ended
(`shared_month_closing_counted_usd`), or `null` and why.
The other two programs must be the versions that use this lock.

Monetary values are not rounded to zero. Actual cost is recomputed from token usage and
recorded/current prices rather than trusted from `cost_status` alone. Bad timestamps and
unreadable rows are flagged, not silently dropped.

Resume filenames use the shot's original unfiltered source index, so changing `--only`
does not re-pay an exact stable-name candidate. Any fuzzy legacy filename match,
sanitized-stem collision, mixed-type shot-ID ambiguity, or orphaned `.tmp` from an
interrupted write stops for manual review instead of misattributing a shot or paying again. Image bytes are published by
one step that never replaces a file (a rename on Windows, a hard link elsewhere); a handled
write failure leaves no partial destination PNG.

Unknown, partial, zero-without-usage, negative, or non-numeric usage is never treated as
free. Unknown actuals and unreadable/unpriced legacy rows produce
`RECONCILIATION_REQUIRED` and block another paid run. A failed request is logged with its
numeric reserve and unknown actual, then stops. Missing response usage does the same. If
verified actual cost exceeds reserve, the higher actual amount is logged and the run stops
before another call. These gates do not prove that a user-supplied reserve is an upper
bound; they prevent silent undercounting and make any excess visible.

The two priced models, `gpt-image-2.6-sunburst` and `gpt-image-2.6-flare`, cost $30 per
million output tokens, $8 per million picture input tokens and $5 per million text input
tokens (OpenAI's pricing page, read 2026-12-26). One 1536x1024 picture is about $0.034 at
medium and $0.041 at high, before input. All input is counted at $8, so a logged cost can be
slightly too high and never too low. `gpt-image-2` has no price here on purpose: OpenAI shuts
it down on 2027-02-10. A paid run still needs Jason's approval. No paid run is part of the
documentation or test workflow.

## Remaining limits

- The live HTTP/multipart path and the provider's actual `usage` response shape are
  **DO NOT KNOW / UNVERIFIED**; tests use fake responses only.
- Programs that write to the shared log without the shared lock are counted only once they
  have logged a call. A malformed row blocks paid runs even when another program wrote it;
  that is deliberate.
- Intent completion is superseded across the whole log, including month boundaries. An
  unresolved prior-month intent carries a separate numeric reserve and blocks the next
  month with `RECONCILIATION_REQUIRED`; it is not forgotten or silently added to the new
  month's spend. Manual reconciliation is still required for legacy unknown rows.
- Actual-cost verification proves internal token/price arithmetic, not row authenticity.
  Monetary tracking refuses values below `1e-9` USD as an engineering floor against float
  underflow; this is not a provider minimum or price claim.
- Lock contention stops with an error before spend; it does not produce a render or a
  successful manifest.

## Tests

```
py -m pytest -q
py -m unittest discover -s tests
```

Synthetic shot lists, temporary ledger homes, and fake API payloads only — no key, real
network call, real spend, or paid run.

— Vibe Computer Code
