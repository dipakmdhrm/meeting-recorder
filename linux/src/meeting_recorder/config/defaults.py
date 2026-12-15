"""
Defines application-wide constants and default configuration settings. This includes app
identification, supported Gemini models, default prompts for transcription and summarization, and
audio quality presets.
"""

from __future__ import annotations

from typing import Any

APP_ID = "io.github.dipakmdhrm.MeetingRecorder"
APP_NAME = "Meeting Recorder"
CONFIG_DIR = "~/.config/meeting-recorder"
CONFIG_FILE = "~/.config/meeting-recorder/config.json"
DEFAULT_OUTPUT_FOLDER = "~/meetings"

TRANSCRIPTION_SERVICES = ["gemini", "elevenlabs", "assemblyai", "soniox", "whisper", "whisper_cpp"]
SUMMARIZATION_SERVICES = ["gemini", "ollama"]

# Allowed LLM request timeout values (minutes). Gemini 4 Carbon's docs recommend
# client timeouts of at least 15 minutes for hard prompts.
LLM_TIMEOUT_OPTIONS = [1, 2, 3, 5, 8, 10, 15]

# The default works on a free-tier API key; Gemini 4 Carbon/Neon and 3.1 Pro
# preview are paid-tier only.
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"

# AssemblyAI batch models: STT-3.7 is the most accurate (32 languages);
# Universal-2 covers 99 languages at a lower price.
ASSEMBLYAI_MODELS = ["assemblyai-stt-3-7", "universal-2"]
DEFAULT_ASSEMBLYAI_MODEL = ASSEMBLYAI_MODELS[0]

GEMINI_MODELS = [
    DEFAULT_GEMINI_MODEL,
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-3.1-pro-preview",
]

# Thinking level sent with Gemini requests, set separately for transcription and
# summarization. "default" sends none, leaving
# each model on its own default. Low cut cost 40-77% in our transcription tests
# with no loss of speaker-label accuracy on Gemini 4 Carbon/Neon.
GEMINI_THINKING_LEVELS = ["default", "low", "medium", "high"]
DEFAULT_GEMINI_THINKING_LEVEL = "low"

# Models offered by earlier versions, mapped to their replacement so an upgraded
# config keeps working. gemini-pro-latest currently serves gemini-3.1-pro-preview,
# so Pro users see no change. Any other unknown model falls back to the default.
GEMINI_MODEL_MIGRATIONS = {
    "gemini-pro-latest": "gemini-3.1-pro-preview",
    "gemini-2.5-pro": "gemini-3.1-pro-preview",
    "gemini-flash-latest": DEFAULT_GEMINI_MODEL,
    "gemini-flash-lite-latest": DEFAULT_GEMINI_MODEL,
    "gemini-3-flash-preview": DEFAULT_GEMINI_MODEL,
    "gemini-3.1-flash-lite-preview": DEFAULT_GEMINI_MODEL,
    "gemini-2.5-flash": DEFAULT_GEMINI_MODEL,
    "gemini-2.5-flash-lite": DEFAULT_GEMINI_MODEL,
}

# Whisper STT model list (for local transcription)
WHISPER_MODELS = [
    "large-v3-turbo",
    "distil-large-v3",
    "large-v3",
    "medium",
    "small",
]

# Maps model name -> HuggingFace repo ID (used for cache-presence check)
WHISPER_HF_REPOS = {
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "Systran/faster-whisper-large-v3-turbo",
}

WHISPER_MODEL_INFO = {
    "small": {"size": "~500 MB", "note": "Fast, lower accuracy"},
    "medium": {"size": "~1.5 GB", "note": "Good balance"},
    "distil-large-v3": {"size": "~1.5 GB", "note": "Fast, near-large quality"},
    "large-v3-turbo": {"size": "~1.6 GB", "note": "High quality, 8× faster than large-v3"},
    "large-v3": {"size": "~3 GB", "note": "Best accuracy, slow on CPU"},
}

# whisper.cpp STT model list (GGML weights, for local transcription with GPU
# acceleration on AMD/Apple/Vulkan as well as NVIDIA/CPU).
WHISPER_CPP_MODELS = [
    "large-v3-turbo",
    "large-v3",
    "medium",
    "small",
]

# Maps model name -> ggml-*.bin filename in the HuggingFace ggerganov/whisper.cpp repo.
WHISPER_CPP_GGML_FILES = {
    "small": "ggml-small.bin",
    "medium": "ggml-medium.bin",
    "large-v3": "ggml-large-v3.bin",
    "large-v3-turbo": "ggml-large-v3-turbo.bin",
}

WHISPER_CPP_GGML_BASE_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"

WHISPER_CPP_MODEL_INFO = {
    "small": {"size": "~470 MB", "note": "Fast, lower accuracy"},
    "medium": {"size": "~1.5 GB", "note": "Good balance"},
    "large-v3-turbo": {"size": "~1.6 GB", "note": "High quality, fast"},
    "large-v3": {"size": "~3 GB", "note": "Best accuracy, slower"},
}

# Acceleration backends the whisper.cpp engine can be built/run with.
# "auto" detects the GPU at build/run time (see services.whisper_cpp_service).
WHISPER_CPP_BACKENDS = ["auto", "cuda", "rocm", "vulkan", "metal", "cpu"]

# Ollama LLM model list (for local summarization)
OLLAMA_MODELS = [
    "phi4-mini",
    "gemma3:4b",
    "qwen2.5:7b",
    "llama3.1:8b",
    "gemma3:12b",
]

OLLAMA_MODEL_INFO = {
    "phi4-mini": {"size": "~3 GB", "note": "Lightest, good quality"},
    "gemma3:4b": {"size": "~4 GB", "note": "Good quality"},
    "qwen2.5:7b": {"size": "~5 GB", "note": "Very capable"},
    "llama3.1:8b": {"size": "~5 GB", "note": "Very capable"},
    "gemma3:12b": {"size": "~8 GB", "note": "Best quality, high RAM required"},
}

OLLAMA_DEFAULT_HOST = "http://localhost:11434"

DEFAULT_CONFIG: dict[str, Any] = {
    "transcription_service": "gemini",
    "summarization_service": "gemini",
    "gemini_api_key": "",
    "elevenlabs_api_key": "",
    "assemblyai_api_key": "",
    "assemblyai_model": DEFAULT_ASSEMBLYAI_MODEL,
    "soniox_api_key": "",
    "gemini_transcription_model": DEFAULT_GEMINI_MODEL,
    "gemini_summarization_model": DEFAULT_GEMINI_MODEL,
    "gemini_transcription_thinking_level": DEFAULT_GEMINI_THINKING_LEVEL,
    "gemini_summarization_thinking_level": DEFAULT_GEMINI_THINKING_LEVEL,
    "output_folder": DEFAULT_OUTPUT_FOLDER,
    "recording_quality": "high",
    "call_detection_enabled": False,
    "start_at_startup": False,
    "auto_title": True,
    "processing_countdown_enabled": False,
    # When True the window process exits on close (idle-in-tray ~20 MB) and the
    # daemon respawns a fresh window on demand, costing a cold-start delay on
    # every reopen. Default off keeps the window resident (hidden) on close so
    # reopening is instant, at the cost of keeping GTK/libadwaita in RAM
    # (~100 MB idle once a window has been opened). Enable on low-memory systems.
    "low_memory_mode": False,
    "llm_request_timeout_minutes": 5,
    "whisper_model": "large-v3-turbo",
    "whisper_cpp_model": "large-v3-turbo",
    "whisper_cpp_backend": "auto",
    "ollama_model": "phi4-mini",
    "ollama_host": "http://localhost:11434",
    # Empty string means "use the built-in default prompt".
    # Storing the prompt text directly lets the user revert to the default
    # by clearing the field, without needing a separate "use default" flag.
    "transcription_prompt": "",
    "summarization_prompt": "",
    "title_prompt": "",
}

# A single call start can trigger multiple source-output events (browser tabs, virtual
# devices). This window collapses the burst into one notification.
CALL_DETECTION_DEDUP_WINDOW = 10

# Recording format
AUDIO_FORMAT = "mp3"

# FFmpeg quality mapping (-q:a for libmp3lame)
# 2: ~190kbps, 5: ~130kbps, 7: ~100kbps, 9: ~64kbps
RECORDING_QUALITIES = {
    "very_high": ("Very High Quality (~190kbps)", "2"),
    "high": ("High Quality (~130kbps)", "5"),
    "medium": ("Medium Quality (~100kbps)", "7"),
    "low": ("Low Quality (~64kbps)", "9"),
}

SUMMARIZATION_PROMPT = """\
You are a meeting assistant. Given the following meeting transcript, produce concise, \
well-structured meeting notes in Markdown format.

The transcript may include speaker labels (e.g. **Speaker 1:**, **John:**). \
Where speaker labels are present, reference speakers by name or label when attributing \
decisions and key points.

Structure the notes as follows:
1. A brief summary of the meeting (2-4 sentences).
2. Key discussion points and decisions, attributed to speakers where identifiable.
3. If and only if there are clear action items mentioned in the meeting, add an \
## Action Items section at the very end. List each item as a checkbox with the owner \
if known (e.g. `- [ ] John to send the report by Friday`). \
If there are no action items, omit this section entirely — do not write "None".

TRANSCRIPT:
{transcript}
"""

TITLE_PROMPT = (
    "Generate a concise 3-6 word title for this meeting based on the content below. "
    "Return only the title text, nothing else.\n\n{transcript}"
)

GEMINI_TRANSCRIPTION_PROMPT = """\
Transcribe this audio recording exactly as spoken.

Label each speaker turn with a timestamp and speaker label on a new line, for example:

[00:00:05] **Alice:** Hello, can everyone hear me?
[00:00:09] **Bob:** Yes, loud and clear.

Rules:
- Try to infer each speaker's name from the conversation (e.g. if someone is addressed \
by name or introduces themselves). Use that name as their label.
- If a name cannot be determined, label speakers as **Person 1:**, **Person 2:**, etc., \
assigned in the order they first speak. Use the same label consistently for the same speaker.
- Start each new speaker turn on a new line.
- Timestamps should be in [HH:MM:SS] format, incremented roughly every turn.
- Transcribe faithfully in whatever language is spoken; do not translate.
"""
