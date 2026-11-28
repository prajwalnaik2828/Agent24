"""Tests for audit trace logging and redaction."""

from pathlib import Path
import re
import pytest

from agent.constants import MAX_TRACE_STRING_CHARS, REDACTED
from agent.trace import TraceWriter, new_run_id, read_trace
from agent.util import fingerprint_text


def test_run_id_format():
    # Proves: new_run_id() generates an ID matching run-YYYYMMDD-HHMMSS-<6 lowercase hex>.
    rid = new_run_id()
    assert re.match(r"^run-\d{8}-\d{6}-[0-9a-f]{6}$", rid)


def test_trace_line_has_exactly_11_fields(tmp_path: Path):
    # Proves: Written trace events contain exactly the 11 required fields.
    writer = TraceWriter(tmp_path, "run-test-01")
    writer.write_event(
        step=1,
        state="DETECT",
        event="run_started",
        tool=None,
        args={},
        result_summary="Starting run",
        policy="n/a",
        reason="initial startup",
        cost_usd=0.0,
    )
    events = read_trace(writer.file_path)
    assert len(events) == 1
    event = events[0]
    expected_fields = {
        "ts",
        "run_id",
        "step",
        "state",
        "event",
        "tool",
        "args",
        "result_summary",
        "policy",
        "reason",
        "cost_usd",
    }
    assert set(event.keys()) == expected_fields
    assert event["run_id"] == "run-test-01"
    assert event["step"] == 1
    assert event["state"] == "DETECT"
    assert event["event"] == "run_started"
    assert event["tool"] is None
    assert event["args"] == {}
    assert event["result_summary"] == "Starting run"
    assert event["policy"] == "n/a"
    assert event["reason"] == "initial startup"
    assert event["cost_usd"] == 0.0


def test_events_append_in_order(tmp_path: Path):
    # Proves: Several events append in sequential order into the trace file.
    writer = TraceWriter(tmp_path, "run-test-02")
    writer.write_event(step=1, state="DETECT", event="run_started")
    writer.write_event(step=2, state="EXTRACT", event="state_change")
    writer.write_event(step=3, state="DONE", event="run_finished")

    events = read_trace(writer.file_path)
    assert len(events) == 3
    assert [e["event"] for e in events] == ["run_started", "state_change", "run_finished"]
    assert [e["step"] for e in events] == [1, 2, 3]


def test_timestamp_is_utc_and_ends_in_z(tmp_path: Path):
    # Proves: The timestamp field is UTC formatted in ISO-8601 ending in Z with milliseconds.
    writer = TraceWriter(tmp_path, "run-test-03")
    writer.write_event(step=0, state="DETECT", event="run_started")

    events = read_trace(writer.file_path)
    ts = events[0]["ts"]
    assert ts.endswith("Z")
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$", ts)


def test_unknown_event_rejected_no_file_created(tmp_path: Path):
    # Proves: An unknown event type raises ValueError and creates no trace file.
    writer = TraceWriter(tmp_path, "run-test-04")
    with pytest.raises(ValueError) as exc_info:
        writer.write_event(step=0, state="DETECT", event="invalid_event_type")
    assert "Unknown event type" in str(exc_info.value)
    assert not writer.file_path.exists()


@pytest.mark.parametrize(
    "bad_id",
    [
        "../evil",
        "a/b",
        "",
        "a" * 65,
        "run id with space",
        "run@id",
    ],
)
def test_bad_run_ids_rejected(tmp_path: Path, bad_id: str):
    # Proves: Invalid run IDs with traversal, illegal characters, or wrong length are rejected.
    with pytest.raises(ValueError):
        TraceWriter(tmp_path, bad_id)


def test_secret_key_names_redacted_nested_and_normal_kept(tmp_path: Path):
    # Proves: Dictionary keys containing secret keywords are redacted at any depth while normal keys are preserved.
    writer = TraceWriter(tmp_path, "run-test-05")
    raw_args = {
        "api_key": "topsecret123",
        "user_password": "mypassword",
        "oauth_token": "tokenval",
        "authorization_header": "Bearer xyz",
        "regular_param": "keep_this",
        "nested": {
            "secret_field": "nestsecret",
            "normal_field": "visible",
        },
    }
    writer.write_event(step=1, state="DETECT", event="tool_call", tool="test_tool", args=raw_args)

    events = read_trace(writer.file_path)
    args = events[0]["args"]
    assert args["api_key"] == REDACTED
    assert args["user_password"] == REDACTED
    assert args["oauth_token"] == REDACTED
    assert args["authorization_header"] == REDACTED
    assert args["regular_param"] == "keep_this"
    assert args["nested"]["secret_field"] == REDACTED
    assert args["nested"]["normal_field"] == "visible"


def test_known_secret_values_removed_from_free_text_and_reason(tmp_path: Path):
    # Proves: Known secret values of 8+ characters are redacted from free text and the reason field.
    known_secret = "super_confidential_key"
    writer = TraceWriter(tmp_path, "run-test-06", secret_values=[known_secret])
    writer.write_event(
        step=1,
        state="DETECT",
        event="tool_call",
        tool="test_tool",
        args={"message": f"prefix-{known_secret}-suffix"},
        result_summary=f"Result includes {known_secret} here",
        reason=f"Denied because of {known_secret}",
    )

    events = read_trace(writer.file_path)
    e = events[0]
    assert known_secret not in e["args"]["message"]
    assert f"prefix-{REDACTED}-suffix" == e["args"]["message"]
    assert known_secret not in e["result_summary"]
    assert known_secret not in e["reason"]
    assert f"Denied because of {REDACTED}" == e["reason"]


def test_secrets_shorter_than_8_chars_not_redacted(tmp_path: Path):
    # Proves: Secret values shorter than 8 characters are not redacted from text.
    short_secret = "short"
    writer = TraceWriter(tmp_path, "run-test-07", secret_values=[short_secret])
    writer.write_event(
        step=1,
        state="DETECT",
        event="tool_call",
        tool="test_tool",
        args={"message": f"my {short_secret} word"},
        reason=f"reason with {short_secret}",
    )

    events = read_trace(writer.file_path)
    e = events[0]
    assert f"my {short_secret} word" == e["args"]["message"]
    assert f"reason with {short_secret}" == e["reason"]


def test_long_string_truncated_with_exact_suffix(tmp_path: Path):
    # Proves: A 2000-character string becomes exactly the first 500 chars plus '...[TRUNCATED 1500 chars]'.
    long_str = "a" * 2000
    writer = TraceWriter(tmp_path, "run-test-08")
    writer.write_event(
        step=1,
        state="DETECT",
        event="tool_call",
        tool="test_tool",
        result_summary=long_str,
    )

    events = read_trace(writer.file_path)
    res = events[0]["result_summary"]
    expected = ("a" * MAX_TRACE_STRING_CHARS) + "...[TRUNCATED 1500 chars]"
    assert res == expected


def test_invalid_policy_value_rejected(tmp_path: Path):
    # Proves: Invalid policy values are rejected with ValueError.
    writer = TraceWriter(tmp_path, "run-test-09")
    with pytest.raises(ValueError) as exc_info:
        writer.write_event(step=1, state="DETECT", event="tool_call", policy="unauthorized_policy")
    assert "Invalid policy value" in str(exc_info.value)


def test_fingerprint_text_sha256_and_length():
    # Proves: fingerprint_text returns accurate SHA-256 hex digest and character length.
    fp = fingerprint_text("hello")
    assert fp["length"] == 5
    assert fp["sha256"] == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"


def test_second_writer_appends_instead_of_erasing(tmp_path: Path):
    # Proves: A second TraceWriter initialized with the same run ID appends rather than overwriting.
    w1 = TraceWriter(tmp_path, "run-test-10")
    w1.write_event(step=1, state="DETECT", event="run_started")

    w2 = TraceWriter(tmp_path, "run-test-10")
    w2.write_event(step=2, state="DETECT", event="run_finished")

    events = read_trace(w2.file_path)
    assert len(events) == 2
    assert events[0]["event"] == "run_started"
    assert events[1]["event"] == "run_finished"


def test_trace_read_back_unchanged(tmp_path: Path):
    # Proves: Data written to trace can be read back with exact fidelity.
    writer = TraceWriter(tmp_path, "run-test-11")
    writer.write_event(
        step=5,
        state="COMPARE",
        event="tool_result",
        tool="query_history",
        args={"provider": "AcmeEnergy"},
        result_summary="Found plan A",
        policy="allow",
        reason="policy checked",
        cost_usd=0.02,
    )
    events = read_trace(writer.file_path)
    assert len(events) == 1
    e = events[0]
    assert e["step"] == 5
    assert e["state"] == "COMPARE"
    assert e["tool"] == "query_history"
    assert e["args"] == {"provider": "AcmeEnergy"}
    assert e["result_summary"] == "Found plan A"
    assert e["policy"] == "allow"
    assert e["cost_usd"] == 0.02
