# AGENTS.md

Guidance for AI coding agents (Claude, Gemini and others) working in this repository.
`CLAUDE.md` and `GEMINI.md` only import this file; edit this one.

## Git workflow - IMPORTANT

**Never push directly to `main`.** Always work on a feature branch and open a pull request so the GitHub Actions CI pipeline can run tests before merging.

1. Create a branch from the latest `main`:
   ```bash
   git checkout main && git pull
   git checkout -b <descriptive-branch-name>
   ```
2. Commit changes on the branch.
3. Push the branch and open a PR targeting `main`:
   ```bash
   git push -u origin <descriptive-branch-name>
   gh pr create --base main --title "..." --body "..."
   ```
4. Wait for CI to pass. If the CI run surfaces failures, or reviewers leave comments,
   validate each against the actual code; reviewers can be stale or wrong. Address the
   valid ones with commits on the same branch; reply to invalid/stale ones explaining why.
   Resolve the review threads you have handled (GraphQL `resolveReviewThread`), don't just
   reply.
5. **Never merge a PR. Merging is always the user's decision and action**, even when CI
   is green and all review comments are addressed. Stop when the PR is ready and report
   its URL.
6. After the user merges, releases are tagged from `main` (never from a feature branch);
   the auto-release workflow handles this based on which directories changed
   (v* for Linux, android-* for Android).

**One PR per prompt:** create exactly one pull request per user request, even when the
work is large. Use multiple commits on the same branch for reviewability instead of
fanning out into many small PRs; only split when the user explicitly asks.

This applies to all agents: no direct pushes to `main`, and no merges, under any circumstances.

---

## Keep documentation in sync - IMPORTANT

Whenever a change affects user-facing behavior, features, architecture, commands, conventions, or test boundaries, update the relevant docs **in the same PR** so they never drift from the code:

- `README.md`: user-facing features, setup, and workflows (Linux and Android sections)
- `AGENTS.md` (this file): architecture, commands, conventions, and test boundaries

Before opening a PR, re-read both and reconcile anything the change made inaccurate (new screens/services, renamed flows, new settings, changed defaults). Treat doc updates as part of "done", not a follow-up. Describe what a module is for and the non-obvious decisions behind it; don't restate what reading the code shows, and don't list individual tests.

---

## Keep tests meaningful - IMPORTANT

For every change, add or update tests when doing so is meaningful; treat it as part of "done", not a follow-up. "Meaningful" means the test would actually catch a regression in the behavior you changed:

- New or changed logic with a testable contract (parsing, decisions, data transforms, repository/IO, API request/response handling): add or update unit tests that cover the new behavior and its edge cases.
- Fixing a bug: add a test that fails without the fix, so it can't silently regress.
- When the meaningful logic is tangled with hard-to-test platform code (Android ViewModels/Compose, GTK UI, D-Bus), **extract the pure logic into a standalone function and test that** (e.g. `RecordingStopDecision.kt` + `RecordingStopDecisionTest`, `core/engine_api.py` + `test_engine_api.py`). Extract real decisions, not one-line expressions: a check like `if cfg.get("low_memory_mode")` belongs inline where it is used.
- Run the relevant suite before opening a PR: `pytest` (Linux) and/or `./gradlew test` (Android).

Skip new tests only when a change genuinely has no testable behavior (docs, comments, pure formatting, trivial constant tweaks), and say so briefly rather than silently omitting them.

---

## Never break user space - IMPORTANT

Backward compatibility is not optional. Every change must satisfy **both** of these:

- **Existing installs keep working.** A user who already has an older version installed must be able to upgrade without their setup breaking: don't invalidate existing config, stored API keys, on-disk recordings/metadata, or packaging state. When a format or default has to change, ship a migration or a compatible fallback rather than a breaking change.
- **Clean installs still work.** The change must also install and run correctly on a fresh system with no prior version present.

If a change genuinely cannot preserve compatibility, call it out explicitly and provide a migration path; never silently break an existing installation.

On Linux, remember that an upgrade can leave an old daemon running while it spawns children (window, `--process`, `--install`) from the new code on disk, so the D-Bus interface and the child stdout protocol must stay compatible in both directions.

---

## What this repo is

A monorepo with two independent apps that record audio, transcribe it, and generate structured notes. They share the same on-disk recording format (`YYYY-MM-DD_HH-MM[_title]/recording.m4a|mp3 + transcript.md + notes.md`, one flat folder per meeting; a `.recording` lock marks a recording still in progress), so recordings can be opened from either:

- `linux/`: GTK4 + libadwaita desktop applet (Python), runs on Debian/Ubuntu/Fedora/Arch, x86_64 and arm64
- `android/`: Kotlin/Jetpack Compose app (minSdk 31)

---

## Commands

### Linux app

```bash
# Run from source (needs PyGObject from the system, hence --system-site-packages)
python3 -m venv .venv --system-site-packages
.venv/bin/pip install -r linux/requirements.txt
PYTHONPATH=linux/src python3 -m meeting_recorder

# All tests
pytest

# Single test file / single test
pytest linux/tests/processing/test_usage.py
pytest linux/tests/processing/test_usage.py::ClassName::test_name

# Lint + format (CI enforces both; config in pyproject.toml)
ruff check linux/
ruff format linux/

# Type check (CI enforces; strict on processing/, services/, config/)
mypy linux/src/meeting_recorder/processing linux/src/meeting_recorder/services linux/src/meeting_recorder/config
```

`pyproject.toml` sets `testpaths = ["linux/tests"]` and `pythonpath = ["linux/src"]`, so `pytest` works from the repo root. It also holds the ruff config (line length 100; `E402` ignored because PyGObject needs `gi.require_version()` before `gi.repository` imports) and the mypy config (strict on the headless `processing`/`services`/`config` packages, so new code there must be fully annotated; GTK-bound `ui`/`audio`/`detection` are checked leniently).

### Android app

```bash
cd android

./gradlew assembleDebug        # APK: app/build/outputs/apk/debug/app-debug.apk
./gradlew test                 # all unit tests
./gradlew test --tests "com.github.meetingrecorder.MeetingRepositoryTest"

# Kotlin lint (CI enforces; config in android/.editorconfig, intellij_idea
# style, @Composable functions exempt from function-naming)
./gradlew ktlintCheck
./gradlew ktlintFormat         # autofix

adb install -r app/build/outputs/apk/debug/app-debug.apk
```

### CI and releases

`.github/workflows/ci.yml` runs on every PR to `main`: ruff + mypy, the Python tests on 3.10 and 3.12, `.deb`/`.rpm`/`.pkg.tar.zst` package build smoke tests, and the Android debug build with its unit tests and ktlint. `release.yml` builds the Linux packages for `v*` tags; `release-android.yml` builds the signed APK for `android-*` tags.

---

## Linux architecture

### Processes

The app runs as a GTK-free **daemon** plus short-lived children, so the heavy stacks are loaded only while they are needed (idle in the tray is ~20-40 MB instead of ~100 MB+). `__main__.py` dispatches on `core/run_mode.py:resolve_run_mode(argv)`:

- **`--daemon`** (`daemon/app.py:Daemon`): always on, `Gio`/`GLib` only. Runs a GLib main loop and owns the recording lifecycle, the job queue, call detection, the tray, and the D-Bus Engine service. The engine (`daemon/engine.py:Engine`) keeps a plain snapshot and fires `on_change`, which the daemon fans out to the tray and to D-Bus.
- **`--window`** (`ui/window_app.py:WindowApp`): the GTK window, spawned by the daemon on demand (`NON_UNIQUE`, so it doesn't own the bus name); `--window --library` opens it on the Library page. `MainWindow` is a thin renderer: it fetches a snapshot over D-Bus (`ui/engine_proxy.py:EngineProxy`), re-renders on `SnapshotChanged`/`Error`/`Output` signals, and sends clicks back as method calls; the daemon keeps recording regardless. Closing hides the window by default (instant reopen, ~100 MB stays resident); with **Low memory mode** (Settings -> General) closing exits the process instead. The setting is read at close time. A window must never outlive its daemon: `EngineProxy` watches the Engine bus name and quits once a name it saw owned disappears (a crash), and `Daemon.quit()` force-exits the window child on a clean quit.
- **`--process`** (`daemon/processor.py`): one AI job. Importing the Gemini SDK alone costs ~70 MB and Python never unloads a module, so each transcription+summary job runs in a child that loads the heavy stack, writes transcript.md/notes.md, and exits. `--process --title <meeting dir>` is the Library's AI-title button: the *window* spawns it, so the SDK stays out of the window too.
- **`--install`** (`daemon/installer.py`): one model/engine install or download (Settings -> Models), spawned and tracked by the daemon (`daemon/install_manager.py`) so it survives the window closing. Installs are keyed by `core/install_spec.py:install_key` (same request dedups, different models run concurrently); progress reaches the open Models page as `InstallProgress`/`InstallFinished` signals and `GetInstalls()` lets a reopened window re-attach. Read-only status checks still run in the window.
- **no flag** (`client.py`): ensure the daemon is running (spawn it detached if not), then call `OpenWindow`. This is what the launcher and the tray "Open" invoke.

`utils/autostart.py` writes the login entry with `--daemon` and migrates a legacy entry on daemon startup.

### Process boundaries

- **D-Bus** (`io.github.dipakmdhrm.MeetingRecorder.Engine`): `core/engine_api.py` is the single definition: bus name/path/interface, the `METHODS` and `SIGNALS` signature tables, the introspection XML generated from them, and `method_handlers()` mapping each method to its callable. `daemon/dbus_service.py:EngineService` dispatches through that map (methods with no return value reply first, then run) and owns the single window child (`OpenWindow` spawns it or emits `PresentWindow`). `EngineProxy.call(method, *args)` is fire-and-forget and `call_value()` is the synchronous form for the few methods that return a string. The snapshot payload is the pure `core/wire.py` (`Snapshot`/`JobView`, tolerant of missing keys). Adding a method means one `METHODS` entry plus one handler.
- **Children** (`daemon/child_io.py`): children report on stdout, one `PREFIX:payload` line per message (`STATUS`, `USAGE`, `RESULT`, `ERROR`; anything else is ignored). `emit()` writes them; `spawn_child()` starts `python -m meeting_recorder <args>` with `Gio.Subprocess` (fork+exec, never a bare fork: the daemon has threads, D-Bus connections and a live ffmpeg child), reads stdout/stderr on the GLib loop, and calls back on the main thread; `ChildHandle.cancel()` kills the child and suppresses its exit callback. On failure `failure_message()` appends the tail of the child's stderr, where pip/cmake/ffmpeg put the real reason. `USAGE:` is optional, so an older daemon ignores it.

### Recording

- **Audio** (`audio/`): `recorder.py` runs one `ffmpeg` reading PulseAudio/PipeWire sources (`-f pulse`); `mixer.py` builds the command. Mic+system mode `amerge`s mic (left) and sink monitor (right) into a true-stereo MP3 with `highpass=f=80`, keeping speakers separable for transcription; mic-only mode skips the monitor to avoid echo. Device names are resolved once in `start()` via `devices.py` (`pactl`). Pause ends the current ffmpeg segment and resume starts the next; `stop(on_done)` joins the segments (`mixer.build_concat_command`), so paused time is excluded. ffmpeg runs under `Gio.Subprocess` and its exit arrives on the main loop, so the recorder has no threads: an unexpected exit is reported via `on_error`, and a failed join is reported to `on_done` with the segments kept. The spawner is injected for tests. A `.recording` lock in the meeting folder hides it from the Library until the audio is written; `recovery.py` joins the segments of a recording the daemon never finished (crash, logout) at daemon startup, skipping folders without Linux segments (e.g. a synced Android recording).
- **Lifecycle** (`core/recording_controller.py`): `RecordingController` owns the recorder and the authoritative `State` (`core/state_machine.py`: IDLE/RECORDING/PAUSED plus the `can_transition` legality table). Every way a recording ends (stop, cancel and keep, cancel and discard, ffmpeg dying) goes through one `_finish(Outcome)`; `on_finished` fires once the recorder has written or deleted the audio, so processing always sees the complete file, and a new recording can start meanwhile (the status reads "Saving recording..."). When ffmpeg dies mid-recording, the audio so far is kept and processed. The recorder factory is injected, so the lifecycle is unit-tested headless.
- **Engine** (`daemon/engine.py`): renders the controller into the snapshot (`status_text()` is the one place the status line is worded) and refreshes the timer once a second while recording. The optional processing countdown is a **job**, not a recording state: the stopped recording's job shows "Starting transcription in Ns..." with the usual Cancel and its processor launches when it runs out. The wire still carries `countdown` and `CancelCountdown` for windows from older versions, and the window still renders an older daemon's `countdown` state. Quitting waits (up to 15 s) for an active recording to be saved.
- **Call detection** (`detection/`): `AudioWatcher` runs `pactl subscribe` on its own thread and reports new mic-capture streams (`is_call_start_event()`); a dead pactl is restarted with exponential backoff (1 s to 60 s, reset after a healthy minute). `CallDetector` adds a notification dedup window.

### Jobs and background work

- **Job queue** (`core/job.py`, `core/job_manager.py`): `Job` carries the paths, label, `JobStatus` and a `cancelled` flag; `actions_for_status()` is the row-button policy. `JobManager` persists every change to `$XDG_STATE_HOME/meeting-recorder/jobs.json` (atomic, field by field, cancelled jobs excluded). On startup jobs that were processing come back as errors ("Interrupted...") with Retry, errors restore as-is, done jobs are pruned. Cancelling kills the job's `--process` child.
- **Notifications** (`daemon/notifier.py`, policy in the pure `daemon/notification_model.py`): the daemon calls `org.freedesktop.Notifications.Notify` on its own bus connection and handles `ActionInvoked` itself, which is what makes the buttons work (record from "Call Detected", open notes/folder from "Meeting Recorded", open the Library for a recovered recording). Every notification carries the `desktop-entry` hint: the daemon has no window, so without it GNOME Shell can't map a notification to the app and gives each sender PID its own source, and nothing stacks. The body is escaped when the server renders markup. The `ActivationToken` sent with a click is passed on to the window or app it opens so it can take focus on Wayland. The engine reports finished jobs through `on_job_complete` and never notifies itself. `ui/notifications.py` (`notify-send`) is unused but kept because a pre-upgrade daemon imports it lazily from disk. "Open Library" on a running window sends `PresentWindow` then `ShowLibrary`, so a pre-upgrade window that ignores the new signal still comes to the front.
- **Threads** (`core/task_runner.py`): all off-main-thread work in the daemon and the window goes through a `TaskRunner` (`submit(fn, *args, on_done=, on_error=, description=)`), never raw `threading.Thread`; the daemon and `WindowApp` each own one and shut it down with a 10 s grace. Workers only read shared state; jobs, rows and `Meeting` objects change only in the main-thread callbacks. The only other thread is the call detector's own long-lived one.

### AI processing (`processing/`)

- `Pipeline.run()` transcribes, then summarizes, as separate calls (a single dual-prompt call made the model cut transcription short to save output budget for notes), writes the results, and auto-titles untitled meetings. Cancellation is the daemon killing the child, so there is no in-process cancel check.
- `transcription.py` / `summarization.py` are factories returning the configured provider: `providers/gemini.py`, `elevenlabs.py`, `assemblyai.py` and `soniox.py` (transcription only), `whisper.py` (faster-whisper), `whisper_cpp.py`, `ollama.py` (summarization only). Providers implement `.transcribe()` or `.summarize()` and optionally `.unload()` to free VRAM; before a local Whisper engine runs, loaded Ollama models are evicted.
- `title.py` holds the one copy of title generation (`generate_title` with the title prompt, `apply_title` writing meeting.json then renaming the folder), used by the pipeline and the `--title` child. It checks only the summarization key (`summarization_key_error`), so a missing transcription key doesn't block a title.
- Transient network failures (timeouts, resets, 5xx, 429) are retried with backoff by `core/retry.py:retry_on_transient()` around the Gemini calls, every ElevenLabs/AssemblyAI/Soniox request (through `providers/_http.py:send`) and the Ollama call; permanent errors fail immediately.
- **Gemini lineup** (`config/defaults.py`): `GEMINI_MODELS` is `gemini-3.8-flash` (default, works on a free-tier key, kept first), `gemini-4-carbon`, `gemini-4-neon`, `gemini-4-hydrogen`, `gemini-3.1-pro-preview`. Removed ids are migrated in memory by `settings.migrate_gemini_model()` on `load()` (`gemini-pro-latest`/`gemini-2.5-pro` -> `gemini-3.1-pro-preview`, anything else -> default). The thinking level is set per stage (`gemini_transcription_thinking_level` / `gemini_summarization_thinking_level`: `default`/`low`/`medium`/`high`, both default `low`; titles use the summarization level) and sent by `providers/gemini.py:_generate_config()`.
- **Cloud transcription** (ElevenLabs, AssemblyAI, Soniox) uses stdlib urllib through an injectable `http_open` and shares two helpers: `providers/_http.py` (`send()` for one request with retries and "<service> error: ..." messages, `poll_until()` for async jobs, `encode_multipart()`, `best_effort()` for cleanup calls) and `providers/diarized.py` (`format_turns()`, the shared `[HH:MM:SS] **Name:** text` renderer, unnamed speakers as `Person N`). ElevenLabs Scribe names speakers itself; the transcription prompt is not used by any of the three. AssemblyAI (model from `assemblyai_model`; STT-3.7 lists Universal-2 as its language fallback via `transcript_request()`) and Soniox (`stt-async-v6`) upload, create a job and poll; their copies on the provider side are deleted afterwards (AssemblyAI the transcript, Soniox the transcription and then the file) after success, job errors and timeouts, and a failed cleanup is logged, never raised.
- **Speaker-name pass:** AssemblyAI and Soniox only number speakers, so their providers set `needs_speaker_names = True` and `Pipeline._name_speakers()` sends the `Person N` transcript to the summarization provider with `speaker_names.SPEAKER_NAMES_PROMPT` (names stated in the conversation, else null), recorded as usage stage `speaker_names`. The pure `parse_name_mapping()` (drops unknown labels and placeholder, over-long or duplicated names) and `apply_names()` (rewrites only `**Person N:**` markers) apply it before summarization. Best effort: any failure keeps the `Person N` labels.
- **AI usage** (`usage.py`, stdlib only): every provider reports one `UsageRecord` per successful response through the best-effort `report_usage()` (never raises, so recording can't fail a job). The pipeline appends each record to the meeting's `usage.json` as the call completes (atomic; a damaged file is moved to `usage.json.bad`), relabelling title calls with `with_stage()`. Records hold only what the call did (service, model, tokens, audio seconds); `UsageRecord.cost_usd` is computed when read from the dated paid-tier price table as it stands today (thinking billed as output, cached at the cache rate, the 3.1 Pro long-prompt tier, per second of audio for ElevenLabs $0.20/h, AssemblyAI $0.23/h STT-3.7 or $0.17/h Universal-2 and Soniox $0.10/h with speaker labels included, local engines $0), so price changes apply to old meetings too. Files from earlier versions also stored `cost_usd`/`price`; those fields are ignored. `read_usage()` never raises and returns `[]` for old meetings. The Library shows totals and a per-call popover; job rows show the job's cost via the `USAGE:` line. Android ignores the file.

### Local engines and installers

The base install is **Gemini-only** (`linux/requirements.txt` has no local-engine deps). From Settings -> Models the user can add `whisper` (faster-whisper via pip; CTranslate2, so NVIDIA/CPU only), `whisper_cpp` (built from source for AMD ROCm/Vulkan, Apple Metal, NVIDIA CUDA or CPU; `services/whisper_cpp_service.py`), Ollama, and the GPU runtimes (`CudaInstaller`/`RocmInstaller`, picked by `detect_gpu_vendor()`).

**Installer security conventions** (`services/system_installer.py`): no `os.system`; commands are argv lists run without a shell and logged first; privilege elevation via `build_privileged_command()` (`pkexec`, `sudo` fallback) with only fixed/validated snippets; the Ollama install script is downloaded over HTTPS to a temp file with its SHA-256 logged and run from disk, never `curl | sh`. Test seams are `which_fn`/`run_fn`/`capture_fn`/`fetch_fn`.

### Config and keys

`~/.config/meeting-recorder/config.json`, `chmod 600`. An empty string for a prompt key means the built-in default (`config/defaults.py`). When a Secret Service is available (GNOME Keyring/KWallet), `settings.save()` stores each API key (`settings._SECRET_FIELDS`: `gemini_api_key`, `elevenlabs_api_key`, `assemblyai_api_key`, `soniox_api_key`) in it via `config/keyring_store.py` and writes only the `@keyring` sentinel to config.json; `load()` resolves them. Each key is its own entry, told apart by a `purpose` attribute; the Gemini key keeps the original default attributes so keys stored by earlier versions still resolve. `migrate_key_to_keyring()` moves legacy plaintext keys once at daemon startup; without a keyring everything stays plaintext in the chmod-600 file. `gemini_key_warning()` / `elevenlabs_key_warning()` are save-time format checks; `missing_transcription_key_warning()` warns at save when AssemblyAI or Soniox is selected without a key (neither documents a key format). `api_key_error()` is the pre-flight check that refuses to start a recording without the needed keys (transcription services map to their key in `_TRANSCRIPTION_KEY_FIELDS`).

### UI (`ui/`, GTK4 + libadwaita)

- No blocking `run()`: dialogs use async `Gtk.AlertDialog` / `Gtk.FileDialog`. GTK4 has no `Gtk.Container`, so build with `append`/`set_child` and `utils/gtk_compat.py` (`iter_children`, `remove_all_children`). Adwaita idioms throughout (`Adw.ToolbarView`, `ViewStack`, preference rows, `Adw.Toast`, `.boxed-list`).
- `main_window.py`: recording controls, job rows (`jobs_panel.py`), errors via `core/errors.py:error_presentation()` (actionable configuration problems get a modal alert, other failures a toast), and the header menu with Preferences and About (`core/app_info.py`, which also resolves the installed package version).
- `settings_dialog.py` is a thin shell; each tab lives in `settings_pages/` (`general.py`, `models.py`, `prompts.py`, shared rows in `widgets.py`). `settings_visibility.py:compute_section_visibility()` is the Models-tab section/separator policy.
- `meeting_explorer.py`: the Library. Row subtitles come from `utils/meeting_format.py:format_meeting_subtitle()`; inline rename and delete run on the window's `TaskRunner`; the AI-title button spawns the `--title` child.
- `tray.py`: a pure-D-Bus StatusNotifierItem (`org.kde.StatusNotifierItem` + `com.canonical.dbusmenu` on `Gio.DBusConnection`, no GTK, no extra dependency) that re-registers if the host restarts. `tray_model.py` holds the pure icon/menu policy (fresh, never-reused dbusmenu ids per rebuild; a recording still being saved shows the processing icon). `NewIcon` is emitted only when the icon changes and stop is a single icon change, because the GNOME AppIndicator extension drops a `NewIcon` that arrives while it is still refreshing from the previous one; per-state artwork from `assets/tray/` is sent as a raw ARGB `IconPixmap`. GNOME needs the AppIndicator extension to show it.
- App icon: `assets/icons/hicolor/` (installed by the install scripts and packaging; `window_app.py:_setup_app_icon()` also registers it when running from source). The desktop file is named after the application id (`io.github.dipakmdhrm.MeetingRecorder.desktop`, with `StartupWMClass`) so the shell maps the window to it.

**Import convention:** provider files use 3-dot relative imports (`from ...config.defaults import ...`). Files outside `meeting_recorder/` use absolute imports.

---

## Android architecture

**Application class & DI:** `MeetingRecorderApp` owns an `AppContainer` (manual container, deliberately no Hilt/Koin at this size) wiring `Config` (SharedPreferences), `MeetingRepository` (file store rooted at `Documents/Meetings/`), a shared `GeminiClient`, and a shared `MeetingProcessor`. ViewModels get these through the shared `appViewModelFactory`; only ViewModels that need a Context stay `AndroidViewModel` (`MainViewModel`, `MeetingsViewModel`). Startup orphan recovery (`recoverOrphanedRecordings()`) runs in an application-scoped coroutine (`SupervisorJob() + Dispatchers.IO`).

**Navigation:** `AppNavGraph` with routes `main`, `settings` (General + Prompts tabs), `meetings`, and `meeting_detail/{meetingPath}` (Notes / Transcript / Audio tabs). Routes are defined once in `ui/nav/Routes.kt`; file paths are passed with `/` encoded as `%2F` via `Routes.encodeMeetingPath`/`decodeMeetingPath`.

**Settings save model:** each tab holds draft state in the Composable; only the Save button calls the ViewModel setters, which write to `Config`. An empty prompt means the built-in default (same as Linux).

**Gemini API** (`data/GeminiClient.kt`): manual OkHttp, no SDK. Resumable upload init -> upload bytes -> poll `GET /v1beta/files/{id}` until `ACTIVE` (the poll response is a flat object, not wrapped in `"file"`) -> `generateContent`. The key goes in the `x-goog-api-key` header, never the URL. Each step is retried on IOException/5xx/429 (2 s doubling, 2 retries, other 4xx fail immediately) through an injectable `delayFn`; retries and polls honor coroutine cancellation. Wire DTOs are private `kotlinx.serialization` classes at the bottom of the file using the shared lenient `Json` from `data/MeetingMeta.kt`; field names must match the REST API exactly.

**Meeting processing** (`data/MeetingProcessor.kt`): the process -> save workflow shared by the record flow and the detail screen: `transcribeAndSummarize()`, `summarizeTranscript()` (no re-upload), `generateTitle()` (best effort, returns null instead of throwing), `saveResults()`/`saveNotes()`. Constructor-injected `GeminiClient`, `MeetingStore` (the storage seam `MeetingRepository` implements), dispatcher and `logWarn` sink, so it is JVM-testable. `util/Mime.kt` holds the extension/MIME mappings; `util/MeetingFormat.kt` mirrors the Linux Library row format (weekday, date, 12-hour time, duration).

**Audio recording** (`audio/`): a foreground service (`RecordingService`, `foregroundServiceType=microphone`) wraps `AudioRecorder` (`MediaRecorder` -> AAC `.m4a`, bitrate from `Config.audioQuality`, default Low / 64 kbps). Capture continues through brief interruptions; if the OS silences the mic mid-recording the audio is kept but not transcribed, and the user is warned. Optional Do Not Disturb while recording. The service is the source of truth for a recording in progress: `RecordingService.status` carries its file, title and start time, and `MainViewModel` follows it (`ServiceStatusDecision.reactToServiceStatus()`), so a ViewModel recreated mid-recording adopts it and a stop from the notification's Stop action is handled like the in-app button. `RecordingStopDecision.decideStopOutcome()` decides what happens after a stop (missing/empty/silenced/countdown/process).

**Importing & recovery:** "Use Existing Recording" imports an external file or re-processes one already in a meeting dir in place. A failed processing run keeps the audio as an audio-only meeting (`saveAudioOnlyAfterFailure`); `recoverOrphanedRecordings()` clears stale `.recording` locks at launch so crashed recordings reappear.

**Detail-screen generation:** generate transcript & notes (when audio exists), generate notes from an existing transcript, or regenerate notes, all through `MeetingProcessor`. `GenerateActionDecision` picks the empty-state button; the Audio tab shows only when `hasAudio`.

**Storage:** `Documents/Meetings/YYYY-MM-DD_HH-MM[_title]/` on external storage. `meeting.json` uses the `@Serializable` `data/MeetingMeta.kt` DTO (field names `title`/`duration_seconds` are shared with Linux, do not rename) with a lenient `Json`; malformed metadata is skipped per entry, and `renameMeeting` edits the raw JSON tree so keys it doesn't own (including Linux-written ones) survive. The root is resolved via `StorageManager.primaryStorageVolume.directory`.

`MANAGE_EXTERNAL_STORAGE` is a **deliberate decision**: the app ships as a GitHub APK (not on the Play Store), and the shared, user-visible `Documents/Meetings/` tree survives uninstall and matches the Linux format. If Play Store distribution becomes a goal, migrate to a SAF tree grant (`ACTION_OPEN_DOCUMENT_TREE`) over the same directory; until then, do not swap the permission model.

---

## Test boundaries

The rule on both platforms: **pure logic and anything that can run against fakes is unit-tested; code that needs a display, a real D-Bus session bus, a real subprocess, or Android platform APIs is not.** Keep that line where it is by extracting decisions out of untested code.

### Linux (`linux/tests/`, mirrors `linux/src/meeting_recorder/`)

- `audio/`: the recorder's segments, lock file, joining, discarding and failure reporting (fake spawner and clock), and startup recovery (temp dirs, fake ffmpeg).
- `core/`: state machine, recording lifecycle (fake recorder), jobs and their persistence, task runner, retry, the D-Bus interface table and handlers, the wire snapshot, run mode, install specs, error presentation, app info.
- `daemon/`: the headless `Engine` (fake controller and processor launcher), the install manager, the child protocol helpers, the `--process` child's stdout protocol, and the notification policy (content, `Notify` arguments, action routing).
- `processing/`: pipeline (fake providers), title generation and the `--title` child, the speaker-name helpers, usage records/pricing/`usage.json`; `processing/providers/` covers each provider via injected HTTP/clients/runners, plus the shared `_http` and `diarized` helpers.
- `config/`: settings validation, model migration, keyring (in-memory `secretstorage` fake).
- `services/`, `detection/`, `utils/`, `ui/`: installers and status checkers (mocks/temp dirs), the audio watcher, meeting scanning/formatting/autostart, and the pure UI policies (tray model, settings visibility, import target).

Not unit-tested: GTK widget construction and dialogs, `EngineProxy`, `EngineService`, `Notifier` and the daemon main loop, `spawn_child` and the launchers' pipe reading, the tray's D-Bus wiring.

### Android (`android/app/src/test/`, JVM only, no Robolectric)

`ConfigTest`, `MeetingRepositoryTest` (with `TemporaryFolder`, including meeting.json compatibility fixtures parsed with an independent `org.json` to prove the format is unchanged), `GeminiClientTest` and `MeetingProcessorTest` (`MockWebServer`), `MimeTest`, `MeetingFormatTest`, `RecordingStopDecisionTest`, `ServiceStatusDecisionTest`, `GenerateActionDecisionTest`, `RoutesTest`.

ViewModels and Compose UI are not unit-tested; extract decisions into standalone functions (`RecordingStopDecision.kt`, `ServiceStatusDecision.kt`, `GenerateActionDecision.kt`) or workflows into constructor-injected classes (`MeetingProcessor`).
