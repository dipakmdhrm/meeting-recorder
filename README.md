# Meeting Recorder

A meeting recorder that transcribes audio and generates structured notes using Google Gemini.

This repository is a monorepo with two independent apps — a Linux desktop applet and a native Android app — that share the same storage format so recordings are accessible from both.

| Path | Contents |
|---|---|
| `linux/` | GTK4 + libadwaita desktop applet (Debian / Ubuntu / Fedora / Arch) |
| `android/` | Native Android app (Kotlin + Jetpack Compose) |

---

## Linux App

### Features

- **Record** system audio + microphone simultaneously, or microphone only
- **Transcribe** with Google Gemini, ElevenLabs Scribe, AssemblyAI, Soniox, or local Whisper (timestamped, speaker-labeled transcript)
- **Summarize** into structured Markdown notes with Google Gemini or local Ollama
- **Meetings browser** — the Library tab lists past meetings with the day of the week, date, time, and duration; rename or delete them
- **Summarize from the library** — re-run summarization for any past meeting from the meetings browser
- **Local models** — run fully offline with no API key required
- **Customizable prompts** — edit transcription and summarization prompts in Settings
- **System tray** integration — a StatusNotifierItem (SNI) exposed over D-Bus; left-click opens the window where the host supports it, otherwise opens the menu
- **Lightweight background daemon** — the app runs as a small GTK-free tray daemon, so recording, transcription, and model installs keep running in the background even with no window open. Closing the window returns to the tray; reopening (tray "Open" or the app icon) shows the current state (an in-progress model install still shows its progress).
- **Low memory mode** — by default the window stays loaded in the background so reopening is instant; enable Low memory mode (Settings → General) to unload it on close instead, so the tray daemon idles at roughly a fifth of the memory at the cost of a brief delay when you reopen
- **Call detection** — optionally monitor for active calls and get notified to start recording
- **Actionable notifications**: start recording straight from the "Call Detected" notification (headphones or speaker mode), open the notes or the meeting folder from "Meeting Recorded", and jump to the Library from a recovered-recording notice. On GNOME they are grouped under Meeting Recorder instead of piling up one by one
- **Start at system startup** — optionally launch the tray daemon automatically on login
- **AI usage and cost**: every AI call is recorded per meeting with its tokens (or audio length for ElevenLabs, AssemblyAI and Soniox) and an estimated cost; the Library shows each meeting's total and a per-call breakdown, and finished jobs show what they cost

### Output Structure

Each recording session creates a folder:

```
~/meetings/
└── 2026-03-04_14-30_Standup/
    ├── recording.mp3
    ├── transcript.md
    └── notes.md
```

While a recording is in progress its folder holds a `.recording` lock and the audio as one or more `recording_segNNN.mp3` segments (one per pause), and the Library hides it. If the app quits unexpectedly mid-recording, the segments are joined into `recording.mp3` the next time it starts, and you are notified so you can process the meeting from the Library.

Folders processed by this version also contain `usage.json`, a record of every AI call made for that meeting (see [AI Usage and Cost](#ai-usage-and-cost)).

### Requirements

- Linux with a supported package manager: **apt** (Debian/Ubuntu/Mint), **dnf** (Fedora/RHEL), or **pacman** (Arch/Manjaro). Works on both **x86_64** and **arm64/aarch64**.
- System packages installed by `linux/install.sh`: `ffmpeg`, `pulseaudio-utils`, `pipewire-pulse`, Python 3 with GTK4 + libadwaita bindings

> **Look & theming:** the app uses **libadwaita**, so it follows your system **light/dark** preference and renders in the Adwaita style. On non-GNOME desktops (KDE, XFCE, Cinnamon, …) it still runs perfectly but keeps the Adwaita look rather than matching a custom desktop theme — this is libadwaita's intended behavior.
- Python packages (installed into a venv): see `linux/requirements.txt`

The base install is **Gemini-only and minimal** — no local engines or GPU libraries are installed by default. Each local option below is installed **on demand** from **Settings → Models** when you choose it.

| Service | Requirement |
|---|---|
| **Gemini** (transcription or summarization) | Free API key from [aistudio.google.com](https://aistudio.google.com) — no local install |
| **ElevenLabs Scribe** (transcription) | API key from [elevenlabs.io](https://elevenlabs.io); the free plan includes some hours of transcription each month |
| **AssemblyAI** (transcription) | API key from [assemblyai.com](https://www.assemblyai.com); new accounts get free credits |
| **Soniox** (transcription) | API key from [soniox.com](https://soniox.com) |
| **Whisper** (local transcription) | Engine (`faster-whisper`) installed on opt-in; model downloaded from HuggingFace (~500 MB – 3 GB); **NVIDIA GPU or CPU** |
| **whisper.cpp** (local transcription, GPU) | Engine built from source on opt-in with the detected backend — **AMD (ROCm/Vulkan), Apple (Metal), NVIDIA (CUDA), or CPU**; GGML model downloaded from HuggingFace |

> Your API keys are stored in the system keyring (GNOME Keyring / KWallet) when one is available, falling back to a permission-restricted config file otherwise.
| **Ollama** (local summarization) | [Ollama](https://ollama.com) installed and running (`ollama serve`); uses NVIDIA/AMD/Apple GPU automatically |

### Installation

#### Option 1: native package (recommended)

Download the package for your distro from the [Releases](../../releases) page.

**Debian / Ubuntu / Mint (.deb)**
```bash
sudo dpkg -i meeting-recorder_*.deb
sudo apt-get install -f   # installs any missing dependencies
# To uninstall:
sudo apt remove meeting-recorder
```

**Fedora / RHEL / openSUSE (.rpm)**
```bash
sudo dnf install ./meeting-recorder-*.rpm
# To uninstall:
sudo dnf remove meeting-recorder
```

**Arch / Manjaro (.pkg.tar.zst)**
```bash
sudo pacman -U meeting-recorder-*.pkg.tar.zst
# To uninstall:
sudo pacman -R meeting-recorder
```

All packages set up a Python venv at `/opt/meeting-recorder/venv` on first install with **only the Gemini-ready essentials**. The local transcription engines (Whisper / whisper.cpp), Ollama, and GPU runtimes (CUDA / ROCm) are installed later, on demand, from **Settings → Models**. The `.deb` and apt repository are architecture-independent (`all`) and work on both amd64 and arm64.

#### Option 2: install.sh (from source)

```bash
git clone <repo-url>
cd meeting-recorder
linux/install.sh
```

`linux/install.sh` detects your package manager (apt / dnf / pacman) and installs all system dependencies, then creates a Python venv with all required packages.

To uninstall:

```bash
linux/uninstall.sh
```

Then launch either way:

```bash
meeting-recorder
# or from your application menu: "Meeting Recorder"
```

> **GNOME users:** The tray is a StatusNotifierItem (SNI), and GNOME has no built-in SNI host, so the icon needs the AppIndicator/KStatusNotifierItem extension to appear. `install.sh` installs it automatically; if you installed via a native package, install it manually:
> ```bash
> # Debian/Ubuntu
> sudo apt install gnome-shell-extension-appindicator
> # Fedora
> sudo dnf install gnome-shell-extension-appindicator
> # Arch
> sudo pacman -S gnome-shell-extension-appindicator
> ```
> Then enable it in the GNOME Extensions app and log out/in.
>
> Whether **left-click focuses the window** or **opens the menu** is decided by the SNI host: hosts that deliver the `Activate` action (e.g. KDE Plasma) focus the window, while the GNOME extension typically opens the menu on any click. KStatusNotifierItem-capable panels on XFCE, MATE, Cinnamon, KDE, LXQt, … show the icon natively without an extension.

### Running from Source

```bash
cd meeting-recorder
python3 -m venv .venv --system-site-packages
.venv/bin/pip install -r linux/requirements.txt
PYTHONPATH=linux/src python3 -m meeting_recorder
```

`python3 -m meeting_recorder` (no flag) is **client** mode: it starts the background
daemon if needed and opens a window. To run the pieces directly, use
`python3 -m meeting_recorder --daemon` (the GTK-free tray daemon) and
`python3 -m meeting_recorder --window` (the GTK window, normally spawned by the daemon).

### Recording Modes

| Mode | What is captured | When to use |
|------|-----------------|-------------|
| **Record (Headphones)** | Microphone + system audio (calls, browser, etc.) | You're wearing headphones — no echo risk |
| **Record (Speaker)** | Microphone only | Laptop speakers — avoids loopback echo |

### Services

#### Transcription

| Service | How it works | Requires |
|---|---|---|
| **Google Gemini** | Audio sent to Gemini API | API key |
| **ElevenLabs Scribe** | Audio sent to the ElevenLabs API, which separates speakers and names them itself | ElevenLabs API key |
| **AssemblyAI** | Audio sent to the AssemblyAI API, which separates speakers; your summarization model then names them | AssemblyAI API key |
| **Soniox** | Audio sent to the Soniox API, which separates speakers; your summarization model then names them | Soniox API key |
| **Whisper** | Runs locally via `faster-whisper` | Engine installed + model downloaded in Settings → Models; NVIDIA GPU or CPU |
| **whisper.cpp** | Runs locally via a from-source whisper.cpp build | Engine built + GGML model downloaded in Settings → Models; **GPU on AMD / Apple / NVIDIA / Vulkan**, or CPU |

#### Summarization

| Service | How it works | Requires |
|---|---|---|
| **Google Gemini** | Text sent to Gemini API | API key |
| **Ollama** | Runs locally via Ollama | Ollama running (`ollama serve`), model pulled in Settings → Models |

Mix and match freely — e.g. Whisper for transcription + Ollama for summarization runs fully offline with no API key.

### First-Time Setup

Open **Settings** (gear icon → **Preferences**, or the tray menu). The gear icon also has an **About Meeting Recorder** entry showing the app version and project links.

1. **General tab** — choose your transcription and summarization services; set output folder and recording quality
2. **Models tab** — configure the selected services:
   - *Gemini*: paste your API key, then choose a model and a thinking level for transcription and for summarization
   - *ElevenLabs Scribe*: paste your ElevenLabs API key
   - *AssemblyAI*: paste your AssemblyAI API key and choose a model
   - *Soniox*: paste your Soniox API key
   - *Whisper*: install the engine (first time), then select a model and click Download
   - *whisper.cpp*: pick an acceleration backend and build the engine (first time), then download a GGML model
   - *Ollama*: set host and click Download next to your preferred model
3. **Prompts tab** — optionally customize the transcription or summarization prompt

### Settings Reference

#### General tab

| Setting | Description |
|---|---|
| Transcription service | Gemini, ElevenLabs Scribe, AssemblyAI or Soniox (cloud), Whisper (local), or whisper.cpp (local, GPU) |
| Summarization service | Gemini (cloud) or Ollama (local) |
| Start at system startup | Launch automatically on login |
| Enable call detection | Monitor for active calls and notify you to start recording |
| Low memory mode | Unload the window from memory when you close it (~20 MB vs. ~100 MB idle in the tray) at the cost of a brief delay when reopening. Off by default — enable on low-memory systems |
| Output folder | Where recordings and notes are saved (default: `~/meetings`) |
| Recording quality | Audio bitrate preset (Very High / High / Medium / Low) |

#### Models tab

**Services**

| Setting | Description |
|---|---|
| Processing timeout | Max time to wait for a Gemini response or a cloud transcription job (1-15 min) |

**Gemini**

| Setting | Description |
|---|---|
| API key | Required when Gemini is selected for transcription or summarization |
| Transcription model / Summarization model | Gemini model for each stage (default `gemini-3.8-flash`) |
| Transcription thinking level / Summarization thinking level | Model default, Low, Medium, or High, set separately for each stage (default Low for both). Thinking tokens are billed as output and count against the model's output limit, so a lower level is faster and cheaper |

Available models:

| Model | Notes |
|---|---|
| `gemini-3.8-flash` | Default. Fastest and cheapest; works on a free API key |
| `gemini-4-carbon` | Most accurate speaker labels in our tests; paid tier only; output limit 32,768 tokens (about an hour of busy conversation) |
| `gemini-4-neon` | Accurate speaker labels, catches short interjections; paid tier only |
| `gemini-4-hydrogen` | Gemini 4 on a free API key; less reliable speaker labels |
| `gemini-3.1-pro-preview` | Pro model; paid tier only |

When upgrading, a model that is no longer offered is switched automatically: `gemini-pro-latest` and `gemini-2.5-pro` become `gemini-3.1-pro-preview` (the model `gemini-pro-latest` already served), and every other old model becomes `gemini-3.8-flash`.

**ElevenLabs Scribe**

| Setting | Description |
|---|---|
| API key | Required when ElevenLabs Scribe is selected for transcription |

Scribe separates speakers and names them from the conversation; speakers it can't name are labeled Person 1, Person 2, and so on. Sound events such as `[laughs]` stay in the transcript. The transcription prompt is not used. It costs about $0.20 per hour of audio. ElevenLabs may use your audio to improve its models unless you opt out in your ElevenLabs account under **Terms and privacy > Data use**.

**AssemblyAI**

| Setting | Description |
|---|---|
| API key | Required when AssemblyAI is selected for transcription |
| Model | `STT-3.7` (default, most accurate, 32 languages; about $0.23 per hour with speaker labels; audio in other languages falls back to Universal-2) or `Universal-2` (99 languages, about $0.17 per hour) |

New AssemblyAI accounts get free credits. The uploaded audio and the transcript are deleted from AssemblyAI as soon as the transcript is saved.

**Soniox**

| Setting | Description |
|---|---|
| API key | Required when Soniox is selected for transcription |

Soniox costs about $0.10 per hour of audio, speaker labels included, and never uses your audio for training. The uploaded file and the transcription are deleted from Soniox as soon as the transcript is saved.

**Speaker names with AssemblyAI and Soniox:** both services separate speakers but only number them. The app then sends the transcript to your summarization model (Gemini or Ollama), which names each speaker from the conversation, for example when someone introduces themselves or is addressed by name. Speakers it can't identify stay as Person 1, Person 2, and so on. This extra call is small and shows in the meeting's usage as "Speaker names". The transcription prompt is not used by either service.

**Whisper**

The Whisper engine (`faster-whisper`) is **not in the base install**. When Whisper is selected and the engine is missing, the section shows an **Install Whisper engine** button; once installed, the model controls appear.

| Setting | Description |
|---|---|
| Whisper model | Model to use for local transcription |
| Model list | Download status and one-click download for each available model |

Available Whisper models:

| Model | Size | Notes |
|---|---|---|
| `large-v3-turbo` | ~1.6 GB | High quality, 8× faster than large-v3 — recommended |
| `distil-large-v3` | ~1.5 GB | Fast, near-large quality |
| `large-v3` | ~3 GB | Best accuracy, slow on CPU |
| `medium` | ~1.5 GB | Good balance |
| `small` | ~500 MB | Fast, lower accuracy |

The `faster-whisper` engine accelerates on **NVIDIA (CUDA)** and otherwise runs on CPU. For **AMD or Apple GPU** acceleration, use the whisper.cpp engine below.

**whisper.cpp (GPU-accelerated)**

A local engine that supports a wider range of GPUs. The engine is **built from source on opt-in** (a build toolchain is installed automatically); until then the section shows a **Build whisper.cpp engine** button.

| Setting | Description |
|---|---|
| Acceleration backend | `auto` (detect), or force `cuda` / `rocm` / `vulkan` / `metal` / `cpu`. Used for both the build and at runtime. The detected backend is shown next to the selector. |
| Model | GGML model to use for local transcription |
| Model list | Download status and one-click download for each available GGML model |

Available whisper.cpp (GGML) models: `large-v3-turbo` (~1.6 GB), `large-v3` (~3 GB), `medium` (~1.5 GB), `small` (~470 MB).

**GPU Acceleration**

This section detects your GPU vendor and offers the matching runtime install: **CUDA** for NVIDIA, **ROCm** for AMD, built-in **Metal** for Apple Silicon, or a note that only CPU is available (in which case Gemini is recommended for speed).

**Ollama**

| Setting | Description |
|---|---|
| Ollama model | Model to use for local summarization |
| Ollama host | Ollama server address (default: `http://localhost:11434`) |
| Model list | Download status and one-click download for each available model |

Available Ollama models:

| Model | Size | Notes |
|---|---|---|
| `phi4-mini` | ~3 GB | Lightest, good quality |
| `gemma3:4b` | ~4 GB | Good quality |
| `qwen2.5:7b` | ~5 GB | Very capable |
| `llama3.1:8b` | ~5 GB | Very capable |
| `gemma3:12b` | ~8 GB | Best quality, high RAM required |

#### Prompts tab

Customize the transcription and summarization prompts. Each has a **Reset to default** button. The `{transcript}` placeholder in the summarization prompt is replaced with the transcript text.

Note: transcription prompts apply to Gemini only — the local Whisper and whisper.cpp engines do not use a prompt.

### Workflow

1. Click **Record (Headphones)** or **Record (Speaker)** to start
2. The timer shows elapsed recording time; **Pause** / **Resume** as needed
3. Click **Stop**. The recording is saved and a job for it appears under Background Jobs; you can start the next recording right away
4. Transcription and summarization run in that job. With **Processing countdown** enabled (Settings -> General), the job first counts down 5 seconds, and its **Cancel** button keeps the audio without processing it
5. When done, links to the transcript and notes files appear in the window

If the audio device disappears mid-recording (for example a headset is unplugged), recording stops with an error and the audio captured so far is kept and processed.

### AI Usage and Cost

Every successful AI call made for a meeting is recorded in its folder's `usage.json`: transcription, speaker naming (AssemblyAI and Soniox), notes, and the auto-generated or AI title. Each record has the time, stage, service and model, the thinking level, and either the input, output, thinking and cached token counts (Gemini, Ollama) or the audio length (ElevenLabs, AssemblyAI, Soniox).

- **Library:** each meeting's row shows its total, e.g. `1h 2m  ·  $0.34 est.`. The info button next to it lists every call with its tokens and cost.
- **Recorder tab:** a finished job shows what that job cost, e.g. `Done  ·  $0.04 est.`. A failed job shows what it spent before failing.

Costs are estimates at paid-tier list prices (Gemini per token, with thinking tokens billed as output; ElevenLabs Scribe at $0.20, AssemblyAI at $0.23 or $0.17, and Soniox at $0.10 per hour of audio). The APIs don't say whether a key is on a free tier, so free-tier usage is shown at the paid price even though it costs nothing. Local engines (Whisper, whisper.cpp, Ollama) are recorded at $0. Costs are worked out from the current price list each time they are shown, so when a price changes, the costs of past meetings change with it. Meetings processed before usage tracking have no usage data and look as before.

### Noise Reduction (Optional)

If your microphone picks up too much ambient noise, enable PipeWire's WebRTC noise suppression:

**Temporary (current session only):**
```bash
pactl load-module module-echo-cancel aec_method=webrtc noise_suppression=true
```

**Permanent:**

Create `~/.config/pipewire/pipewire-pulse.conf.d/echo-cancel.conf`:
```
pulse.cmd = [
  { cmd = "load-module" args = "module-echo-cancel aec_method=webrtc noise_suppression=true" flags = [] }
]
```

Then restart PipeWire:
```bash
systemctl --user restart pipewire pipewire-pulse
```

### Logs

Application logs written to `/var/log/meeting-recorder/` (fallback: `~/.local/share/meeting-recorder/`):

```
app.log    — DEBUG and INFO messages
error.log  — WARNING and above
```

---

## Android App

### Features

- **Record** microphone audio (AAC/M4A) at a configurable quality, captured in a foreground service that survives brief interruptions; stop it from the app or from the recording notification's **Stop** action
- **Transcribe** with Google Gemini
- **Summarize** into structured Markdown notes with Google Gemini
- **Auto-title** — generates a meeting title from the notes when none is provided
- **Generate from the library** — generate the transcript & notes, or regenerate notes, for any meeting from its detail screen
- **Recover failed recordings** — if processing fails, the raw audio is kept in your library so you can generate the transcript & notes later
- **Use Existing Recording** — import an external audio file and transcribe/summarize it
- **Silenced-mic warning** — if the system mutes the mic mid-recording (e.g. an answered call), the audio is kept and you're warned instead of getting a silent transcript
- **Do Not Disturb while recording** (optional) — silence notifications during capture
- **Meetings browser** — browse and read past transcripts and notes, each listed with the day of the week, date, time, and duration (same format as the Linux Library); rename or delete meetings
- **Audio playback** — play back recordings directly in the meeting detail view
- Recordings saved to `Documents/Meetings/` — same structure as the Linux app

### Requirements

- Android 12+ (API 31)
- Google Gemini API key — free from [aistudio.google.com](https://aistudio.google.com)
- "All files access" (`MANAGE_EXTERNAL_STORAGE`) permission — required to read/write `Documents/Meetings/`

### Installation

Download `meeting-recorder-android-*.apk` from the [Releases](../../releases) page, transfer it to your phone, and install it (enable **Install from unknown sources** in Settings if prompted).

### Output Structure

Recordings are saved to `Documents/Meetings/` on external storage, in the same folder layout as the Linux app:

```
Documents/Meetings/
└── 2026-03-04_14-30_Standup/
    ├── recording.m4a
    ├── transcript.md
    └── notes.md
```

### First-Time Setup

1. Open the app and tap the **Settings** icon
2. Paste your Gemini API key and choose a model (`gemini-flash-latest` recommended)
3. Return to the main screen — grant **All files access** when prompted
4. Tap the microphone button to start recording

### Building from Source

```bash
# Requires Android SDK (API 35) and JDK 17
cd android
./gradlew assembleDebug
# APK: app/build/outputs/apk/debug/app-debug.apk

# Release build (requires signing credentials)
set -x KEYSTORE_PASSWORD your_store_pass
set -x KEY_ALIAS meetingrecorder
set -x KEY_PASSWORD your_key_pass
./gradlew assembleRelease
# APK: app/build/outputs/apk/release/app-release.apk
```

---

## Development

### Repository layout

```
linux/
├── src/meeting_recorder/  # GTK4 + libadwaita desktop app (Python)
├── tests/                 # Unit tests
├── packaging/             # .deb / .rpm / PKGBUILD / launcher scripts
├── install.sh / uninstall.sh
└── requirements.txt
android/
├── app/src/main/
│   ├── java/com/github/meetingrecorder/
│   │   ├── audio/         # MediaRecorder wrapper + foreground recording service
│   │   ├── data/          # Config, Meeting, MeetingRepository, GeminiClient
│   │   └── ui/            # Compose screens + ViewModels
│   └── res/
├── app/src/test/          # Unit tests (no device required)
└── build.gradle.kts / settings.gradle.kts
```

### Running Linux tests

```bash
pip install pytest
pytest
```

### Running Android unit tests

```bash
cd android && ./gradlew test
```

### CI

Every pull request to `main` runs:

- **Unit tests** — Python 3.10 and 3.12
- **Package build smoke tests** — builds `.deb` (ubuntu:24.04), `.rpm` (fedora:41), and `.pkg.tar.zst` (archlinux) in distro containers
- **Android debug build** — compiles the Kotlin app with `./gradlew assembleDebug`

Pushing a tag triggers the release workflows:

| Tag pattern | Workflow | Output |
|---|---|---|
| `v*` (e.g. `v1.2.0`) | `release.yml` | `.deb`, `.rpm`, `.pkg.tar.zst` attached to GitHub Release; apt repo on `gh-pages` updated |
| `android-*` (e.g. `android-1.0.0`) | `release-android.yml` | Signed `.apk` attached to GitHub Release |

## License

MIT
