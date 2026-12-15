"""
Tests for the ``--process`` child entry: the protocol lines it writes to stdout.

The pipeline, config loading and log setup are faked, so no AI call, config
file or log directory is touched. The daemon-side launcher needs a real
subprocess and is not covered here.
"""

import json

import pytest

from meeting_recorder.daemon import processor


class FakePipeline:
    fail_with: Exception | None = None

    def __init__(self, *, config, audio_path, transcript_path, notes_path, on_status):
        self.usage_records = []
        self.output_paths = (audio_path, transcript_path, notes_path)
        self._on_status = on_status

    def run(self):
        self._on_status("Transcribing…")
        if self.fail_with is not None:
            raise self.fail_with


@pytest.fixture
def child(monkeypatch):
    monkeypatch.setattr("meeting_recorder.processing.pipeline.Pipeline", FakePipeline)
    monkeypatch.setattr("meeting_recorder.config.settings.load", lambda: {})
    monkeypatch.setattr("meeting_recorder.utils.logging_setup.setup_logging", lambda role: None)
    FakePipeline.fail_with = None
    return FakePipeline


def _run(capsys, *args):
    code = processor.run_processor_child(["meeting-recorder", "--process", *args])
    return code, capsys.readouterr().out.splitlines()


def test_success_reports_status_then_result_paths(child, capsys):
    code, lines = _run(capsys, "/m/a.mp3", "/m/t.md", "/m/n.md")
    assert code == 0
    assert lines[0] == "STATUS:Transcribing…"
    assert lines[-1].startswith("RESULT:")
    assert json.loads(lines[-1][len("RESULT:") :]) == ["/m/a.mp3", "/m/t.md", "/m/n.md"]


def test_failure_reports_error(child, capsys):
    child.fail_with = RuntimeError("quota exceeded")
    code, lines = _run(capsys, "/m/a.mp3", "/m/t.md", "/m/n.md")
    assert code == 1
    assert lines[-1] == "ERROR:quota exceeded"


def test_missing_arguments_report_error(child, capsys):
    code, lines = _run(capsys, "/m/a.mp3")
    assert code == 2
    assert lines[-1].startswith("ERROR:")
