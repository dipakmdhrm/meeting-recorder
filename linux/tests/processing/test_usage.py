"""Tests for per-meeting AI usage records, pricing and usage.json handling."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from meeting_recorder.processing.usage import (
    USAGE_FILE,
    UsageRecord,
    UsageTotals,
    append_usage,
    estimate_cost,
    format_cost,
    new_record,
    read_usage,
    report_usage,
    summarize_usage,
    totals_cost_text,
    usage_breakdown_lines,
    with_stage,
)

NOW = datetime(2026, 12, 15, 10, 2, 11)


def _gemini(stage="transcription", **kw):
    args = {"input_tokens": 1_000_000, "output_tokens": 0, "thinking_tokens": 0, "now": NOW}
    args.update(kw)
    return new_record(stage, "gemini", args.pop("model", "gemini-4-carbon"), **args)


# ── estimate_cost ─────────────────────────────────────────────────────────────


class TestEstimateCost:
    @pytest.mark.parametrize(
        "model, per_million_in, per_million_out",
        [
            ("gemini-3.8-flash", 0.75, 3.75),
            ("gemini-4-carbon", 4.00, 20.00),
            ("gemini-4-neon", 3.00, 15.00),
            ("gemini-4-hydrogen", 1.50, 7.50),
            ("gemini-3.1-pro-preview", 2.00, 12.00),
        ],
    )
    def test_gemini_list_prices(self, model, per_million_in, per_million_out):
        # 100k tokens stays under the 200k long-prompt threshold.
        cost = estimate_cost(
            "gemini", model, input_tokens=100_000, output_tokens=100_000, on=date(2026, 12, 15)
        )
        assert cost == pytest.approx((per_million_in + per_million_out) / 10)

    def test_thinking_tokens_bill_at_output_rate(self):
        cost = estimate_cost(
            "gemini", "gemini-4-carbon", thinking_tokens=1_000_000, on=date(2026, 12, 15)
        )
        assert cost == pytest.approx(20.00)

    def test_cached_tokens_bill_at_cache_rate(self):
        # Input count includes the cached tokens.
        cost = estimate_cost(
            "gemini",
            "gemini-4-carbon",
            input_tokens=1_000_000,
            cached_tokens=400_000,
            on=date(2026, 12, 15),
        )
        assert cost == pytest.approx(0.6 * 4.00 + 0.4 * 0.20)

    def test_pro_long_prompt_tier(self):
        cost = estimate_cost(
            "gemini", "gemini-3.1-pro-preview", input_tokens=250_000, on=date(2026, 12, 15)
        )
        assert cost == pytest.approx(0.25 * 4.00)

    @pytest.mark.parametrize(
        "day, per_million_in", [(date(2026, 12, 31), 0.75), (date(2027, 1, 1), 1.50)]
    )
    def test_flash_price_change_on_new_year(self, day, per_million_in):
        cost = estimate_cost("gemini", "gemini-3.8-flash", input_tokens=1_000_000, on=day)
        assert cost == pytest.approx(per_million_in)

    def test_elevenlabs_bills_audio_per_second(self):
        assert estimate_cost("elevenlabs", "scribe_v3", audio_seconds=1800) == pytest.approx(0.10)

    def test_elevenlabs_without_duration_is_unknown(self):
        assert estimate_cost("elevenlabs", "scribe_v3") is None

    @pytest.mark.parametrize("service", ["whisper", "whisper_cpp", "ollama"])
    def test_local_services_are_free(self, service):
        cost = estimate_cost(service, "any", input_tokens=5_000, output_tokens=5_000)
        assert cost == 0.0

    @pytest.mark.parametrize("service, model", [("gemini", "gemini-9-unknown"), ("other", "x")])
    def test_unknown_model_or_service_has_no_cost(self, service, model):
        assert estimate_cost(service, model, input_tokens=10) is None


# ── new_record ────────────────────────────────────────────────────────────────


class TestNewRecord:
    def test_records_tokens_and_costs_them_on_read(self):
        record = new_record(
            "transcription",
            "gemini",
            "gemini-4-carbon",
            model_version="gemini-4-carbon",
            thinking_level="low",
            input_tokens=3635,
            output_tokens=756,
            thinking_tokens=0,
            now=NOW,
        )
        assert record.time == "2026-12-15T10:02:11"
        assert record.cost_usd == pytest.approx((3635 * 4.00 + 756 * 20.00) / 1_000_000)

    def test_stores_no_cost_or_price(self):
        stored = _gemini().to_dict()
        assert "cost_usd" not in stored and "price" not in stored

    def test_prices_by_concrete_model_version(self):
        record = new_record(
            "transcription",
            "gemini",
            "gemini-pro-latest",
            model_version="gemini-3.1-pro-preview",
            input_tokens=100_000,
            now=NOW,
        )
        assert record.cost_usd == pytest.approx(0.20)

    def test_round_trips_through_dict(self):
        record = _gemini(model_version="gemini-4-carbon", thinking_level="low")
        assert UsageRecord.from_dict(record.to_dict()) == record


# ── usage.json ────────────────────────────────────────────────────────────────


class TestUsageFile:
    def test_append_then_read(self, tmp_path):
        first, second = _gemini(), _gemini(stage="summarization")
        append_usage(tmp_path, first)
        append_usage(tmp_path, second)

        assert read_usage(tmp_path) == [first, second]
        data = json.loads((tmp_path / USAGE_FILE).read_text())
        assert data["version"] == 1
        assert not list(tmp_path.glob("*.tmp"))

    def test_append_keeps_entries_it_cannot_parse(self, tmp_path):
        future = {"time": "t", "stage": "s", "service": "future", "model": "m", "new": 1}
        (tmp_path / USAGE_FILE).write_text(json.dumps({"version": 2, "calls": [future, "junk"]}))

        append_usage(tmp_path, _gemini())

        calls = json.loads((tmp_path / USAGE_FILE).read_text())["calls"]
        assert calls[:2] == [future, "junk"]
        assert len(calls) == 3

    def test_corrupt_file_is_moved_aside(self, tmp_path):
        (tmp_path / USAGE_FILE).write_text("{not json")

        append_usage(tmp_path, _gemini())

        assert (tmp_path / "usage.json.bad").read_text() == "{not json"
        assert len(read_usage(tmp_path)) == 1

    def test_append_never_raises(self, tmp_path):
        missing_dir = tmp_path / "gone"
        append_usage(missing_dir, _gemini())  # no exception
        assert not missing_dir.exists()


class TestOldMeetingsNeverError:
    def test_missing_file(self, tmp_path):
        assert read_usage(tmp_path) == []

    def test_missing_directory(self, tmp_path):
        assert read_usage(tmp_path / "nope") == []

    @pytest.mark.parametrize(
        "content",
        ["", "{not json", "[]", '"text"', '{"calls": {}}', '{"calls": null}', "{}"],
    )
    def test_unusable_file_reads_as_no_usage(self, tmp_path, content):
        (tmp_path / USAGE_FILE).write_text(content)
        assert read_usage(tmp_path) == []

    def test_malformed_records_are_skipped(self, tmp_path):
        good = _gemini()
        calls = [good.to_dict(), "junk", {"stage": "title"}, {**good.to_dict(), "model": 5}]
        (tmp_path / USAGE_FILE).write_text(json.dumps({"calls": calls}))

        assert read_usage(tmp_path) == [good]

    def test_wrong_typed_fields_become_none(self, tmp_path):
        bad_tokens = {**_gemini().to_dict(), "input_tokens": "many"}
        (tmp_path / USAGE_FILE).write_text(json.dumps({"calls": [bad_tokens]}))

        [record] = read_usage(tmp_path)
        assert record.input_tokens is None

    def test_older_files_with_stored_cost_are_recomputed(self, tmp_path):
        # Written by the previous version, which stored a cost and price per call.
        old = {
            **_gemini(input_tokens=1_000_000).to_dict(),
            "cost_usd": 99.0,
            "price": {"input": 99.0},
        }
        (tmp_path / USAGE_FILE).write_text(json.dumps({"version": 1, "calls": [old]}))

        [record] = read_usage(tmp_path)
        assert record.cost_usd == pytest.approx(4.00)  # gemini-4-carbon input rate

    def test_no_records_means_no_totals(self):
        assert summarize_usage([]) is None
        assert totals_cost_text(None) == ""


# ── totals and display ────────────────────────────────────────────────────────


class TestTotalsAndDisplay:
    def test_summarize_usage(self):
        records = [
            _gemini(input_tokens=1000, output_tokens=200, thinking_tokens=50),
            new_record("transcription", "elevenlabs", "scribe_v3", audio_seconds=90.0, now=NOW),
            _gemini(model="gemini-9-unknown"),
        ]
        totals = summarize_usage(records)

        assert totals is not None
        assert totals.calls == 3
        assert totals.unknown_cost_calls == 1
        assert totals.input_tokens == 1_001_000
        assert totals.audio_seconds == 90.0
        assert totals.cost_usd == pytest.approx(records[0].cost_usd + records[1].cost_usd)

    def test_totals_round_trip(self):
        totals = summarize_usage([_gemini()])
        assert UsageTotals.from_dict(totals.to_dict()) == totals

    @pytest.mark.parametrize("payload", [None, "x", {}, {"calls": 0}, {"calls": "2"}])
    def test_unusable_totals_payload(self, payload):
        assert UsageTotals.from_dict(payload) is None

    @pytest.mark.parametrize(
        "usd, text",
        [(None, "cost unknown"), (0.0, "$0.00"), (0.004, "<$0.01 est."), (0.1234, "$0.12 est.")],
    )
    def test_format_cost(self, usd, text):
        assert format_cost(usd) == text

    def test_cost_text_flags_unpriced_calls(self):
        totals = summarize_usage([_gemini(), _gemini(model="gemini-9-unknown")])
        assert totals_cost_text(totals).endswith("+ unpriced calls")

    def test_cost_text_all_unpriced(self):
        totals = summarize_usage([_gemini(model="gemini-9-unknown")])
        assert totals_cost_text(totals) == "cost unknown"

    def test_breakdown_lines(self):
        lines = usage_breakdown_lines(
            [
                _gemini(input_tokens=3635, output_tokens=756, model_version="gemini-4-carbon"),
                new_record(
                    "transcription", "elevenlabs", "scribe_v3", audio_seconds=105.2, now=NOW
                ),
                new_record("summarization", "ollama", "phi4-mini", now=NOW),
            ]
        )
        assert lines[0] == (
            "15 Dec 10:02 AM  Transcription  Gemini gemini-4-carbon"
            "  in 3,635 / out 756 / thinking 0  $0.03 est."
        )
        assert "ElevenLabs scribe_v3  audio 1m 45s  <$0.01 est." in lines[1]
        assert lines[2].endswith("Notes  Ollama phi4-mini  local  $0.00")


# ── reporting hooks ───────────────────────────────────────────────────────────


class TestReportUsage:
    def test_hands_record_to_sink(self):
        seen = []
        record = _gemini()
        report_usage(seen.append, lambda: record)
        assert seen == [record]

    def test_no_sink_does_not_build(self):
        report_usage(None, lambda: pytest.fail("should not build"))

    def test_failures_never_propagate(self):
        def bad_sink(_record):
            raise OSError("disk full")

        def bad_build():
            raise AttributeError("no usage_metadata")

        report_usage(bad_sink, _gemini)  # no exception
        report_usage(lambda r: None, bad_build)  # no exception

    def test_with_stage_relabels(self):
        seen = []
        with_stage(seen.append, "title")(_gemini(stage="summarization"))
        assert seen[0].stage == "title"
        assert with_stage(None, "title") is None


class TestCloudTranscriptionPricing:
    @pytest.mark.parametrize(
        "model, per_hour", [("assemblyai-stt-3-7", 0.23), ("universal-2", 0.17)]
    )
    def test_assemblyai_per_hour_with_speaker_labels(self, model, per_hour):
        cost, _ = estimate_cost("assemblyai", model, audio_seconds=3600)
        assert cost == pytest.approx(per_hour)

    def test_assemblyai_unknown_model_is_unpriced(self):
        assert estimate_cost("assemblyai", "nano", audio_seconds=3600) == (None, None)

    def test_soniox_per_hour(self):
        cost, _ = estimate_cost("soniox", "stt-async-v6", audio_seconds=1800)
        assert cost == pytest.approx(0.05)

    def test_speaker_names_stage_label(self):
        record = new_record(
            "speaker_names", "gemini", "gemini-3.8-flash", input_tokens=100, now=NOW
        )
        assert "Speaker names  Gemini" in usage_breakdown_lines([record])[0]
