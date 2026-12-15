# Gemini model test scripts

Dev-only helpers to compare Gemini models for meeting **transcription** and
**summarization** on your own audio and your own configured prompts/API key. They drive the
Linux app's *real* processing pipeline headlessly (no GTK, no daemon), so the output matches
what the applet would produce — only the model is swappable per run.

These live outside `linux/` and `android/` on purpose: changes here never trigger an
auto-release.

## Scripts

Run them with the **app's virtualenv Python** so the keyring API key resolves (see
Prerequisites). For a system install that's `/opt/meeting-recorder/venv/bin/python`:

```bash
VENV=/opt/meeting-recorder/venv/bin/python   # the app's venv

# Full pipeline: transcription + summarization
$VENV scripts/test-full-gemini.py --audio /path/audio.mp3 \
    --transcription-model gemini-4-carbon --summarization-model gemini-3.8-flash

# Transcription only
$VENV scripts/test-transcription-gemini.py --audio /path/audio.mp3 --model gemini-4-carbon

# Summarization only, from an existing transcript
$VENV scripts/test-summarization-gemini.py --transcript /path/transcript.md --model gemini-3.8-flash
```

All model flags are **optional**. When omitted, the model falls back to your
`~/.config/meeting-recorder/config.json` (`gemini_transcription_model` /
`gemini_summarization_model`). Your custom prompts (or the built-in defaults) and your
keyring-stored API key are loaded the same way the app loads them.

Valid model names are the ones listed in the app's Settings → the `GEMINI_MODELS` list in
`linux/src/meeting_recorder/config/defaults.py` (`gemini-3.8-flash`, `gemini-4-carbon`,
`gemini-4-neon`, `gemini-4-hydrogen`, `gemini-3.1-pro-preview`). Any other model ID the API
accepts works too, since the flag is passed straight through.

### Thinking level

Every script also takes `--thinking-level {minimal,low,medium,high}`. It forces that thinking
level on every Gemini request, overriding the app's own setting, so you can compare models at a
fixed level. Without the flag, the app's configured transcription and summarization thinking
levels are used.

## Output

Each run creates `tmp/test-<YYYYMMDD-HHMMSS>/` at the repo root containing:

- `transcript.md` and/or `notes.md` — the generated output
- `run-info.txt` — models used, per-run elapsed time, and whether each prompt was your
  custom text or the built-in default (handy for side-by-side model comparisons)

`run-info.txt` and the console output also get one `call_N` line per Gemini SDK call
(upload and generate), recording:

- elapsed seconds, and the error if the call failed (so transient-error retries are visible)
- `model_version`: the concrete model that served the request
- `input_tokens`, `output_tokens`, `thinking_tokens`, `cached_tokens` and `total_tokens`

Python logging is enabled at INFO level, so the provider's own token-usage and retry warnings
are printed as well.

The `tmp/` directory is git-ignored.

## Prerequisites

**Use the app's virtualenv Python** (e.g. `/opt/meeting-recorder/venv/bin/python`). It has
the two things a bare system `python3` usually lacks:

- **`google-genai`** — the Gemini SDK.
- **`secretstorage`** — needed to read your API key from the keyring. The app stores the key
  in the system keyring (config.json holds the `@keyring` sentinel); without `secretstorage`
  the key resolves to empty and the scripts exit with an error.

Also make sure the login keyring is unlocked (open the applet once if unsure). Without a
keyring at all, a plaintext `gemini_api_key` in config.json also works.

The scripts print a clear, actionable error and exit if a prerequisite is missing.
