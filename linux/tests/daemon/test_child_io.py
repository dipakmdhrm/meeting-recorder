"""Tests for the pure protocol helpers shared by the child launchers."""

from meeting_recorder.daemon.child_io import failure_message, parse_line, stderr_tail


def test_empty_is_empty():
    assert stderr_tail([]) == ""


def test_joins_lines_with_spaces():
    assert stderr_tail(["a", "b", "c"]) == "a b c"


def test_caps_to_limit_keeping_the_tail():
    lines = ["x" * 100, "y" * 100, "important-tail"]
    out = stderr_tail(lines, limit=20)
    assert len(out) == 20
    assert out.endswith("important-tail")


def test_parse_line_splits_protocol_prefixes():
    assert parse_line("STATUS:Transcribing…") == ("STATUS", "Transcribing…")
    assert parse_line('RESULT:["a", null, null]') == ("RESULT", '["a", null, null]')
    assert parse_line("ERROR:boom: details") == ("ERROR", "boom: details")
    assert parse_line("USAGE:{}") == ("USAGE", "{}")


def test_parse_line_ignores_other_output():
    assert parse_line("Downloading model...") is None
    assert parse_line("DEBUG:not ours") is None
    assert parse_line("") is None


def test_failure_message_without_stderr_is_unchanged():
    assert failure_message("Ollama install failed", [], "Install") == "Ollama install failed"


def test_failure_message_appends_stderr_tail():
    out = failure_message("pip failed", ["error: externally-managed-environment"], "Install")
    assert out.startswith("pip failed")
    assert out.endswith("error: externally-managed-environment")


def test_failure_message_uses_tail_when_message_empty():
    assert failure_message("", ["cmake: not found"], "Install") == "cmake: not found"
