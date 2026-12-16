# Draft Stills

Turns a Shot List Maker JSON's image prompts into **candidate** still images using the
OpenAI image API (`BACKGROUND_OPENAI_API_KEY` only — never `OPENAI_API_KEY`, never printed,
never written to a file). Preview is the default and needs no key; `--run` spends money.

Safeguards per the Dec 15 plan: candidates only (never auto-approved), new output folder
each run, monthly cap (`--monthly-cap`, default $20), lip-sync shots skipped (they need a face
reference), hero shots get a start-frame-only prompt, no real likeness generated unless the
prompt says so.

## Use

```
py -m draft_stills --shotlist 'C:\...\Song - Shot List.json' --output 'C:\...\Draft Stills'            # preview
py -m draft_stills --shotlist 'C:\...\Song - Shot List.json' --output 'C:\...\Draft Stills' --run      # spend
py -m draft_stills ... --only 3 5 7    # selected shots only
```

Paths must be absolute local paths on `C:\` outside OneDrive; output folder must be new.

## Tests

```
py -m unittest discover -s tests
```

Pure tests with synthetic shot lists and a fake API payload — no key, no network, no spend.
