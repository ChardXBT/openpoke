import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import server.services.conversation.summarization.working_memory_log as working_memory_log
from server.services.conversation.summarization.state import LogEntry, SummaryState
from server.services.conversation.summarization.working_memory_log import (
    WorkingMemoryLog,
    get_working_memory_log,
)
from server.services.tenancy import provision_tenant, tenant_context


@pytest.fixture()
def log_path(tmp_path):
    return tmp_path / "nested" / "poke_working_memory.log"


@pytest.fixture()
def memory_log(log_path):
    return WorkingMemoryLog(log_path)


def test_initialize_creates_parent_directory_and_empty_state(log_path, memory_log):
    assert log_path.exists()
    state = memory_log.load_summary_state()
    assert state.summary_text == ""
    assert state.last_index == -1
    assert state.updated_at is None
    assert state.unsummarized_entries == []
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert lines == [
        '<summary_info>{"last_index": -1, "updated_at": null}</summary_info>',
        "<conversation_summary></conversation_summary>",
    ]


def test_initialize_rewrites_an_empty_file_but_preserves_a_nonempty_file(log_path):
    log_path.parent.mkdir(parents=True)
    log_path.write_text("", encoding="utf-8")
    WorkingMemoryLog(log_path)
    assert "summary_info" in log_path.read_text(encoding="utf-8")

    malformed = "not a working memory line\n"
    log_path.write_text(malformed, encoding="utf-8")
    WorkingMemoryLog(log_path)
    assert log_path.read_text(encoding="utf-8") == malformed


def test_append_load_and_render_round_trip_unicode_multiline_and_markup(
    memory_log, monkeypatch
):
    monkeypatch.setattr(
        working_memory_log,
        "now_in_user_timezone",
        lambda fmt: "2026-01-02T03:04:05.123456+05:30",
    )
    payload = 'first line\nsecond <b>&"quoted"</b> 🍣\nthird line'
    memory_log.append_entry("user_message", payload)

    state = memory_log.load_summary_state()
    assert len(state.unsummarized_entries) == 1
    entry = state.unsummarized_entries[0]
    assert entry.tag == "user_message"
    assert entry.payload == payload
    assert entry.timestamp == "2026-01-02T03:04:05.123456+05:30"

    rendered = memory_log.render_transcript()
    assert rendered == (
        '<user_message timestamp="2026-01-02T03:04:05.123456+05:30">'
        'first line\nsecond &lt;b&gt;&amp;"quoted"&lt;/b&gt; 🍣\nthird line'
        "</user_message>"
    )


def test_literal_backslash_sequences_are_distinct_from_encoded_newlines(memory_log):
    payload = "literal \\n stays literal\nC:\\new\\path ends with a real newline\n"
    memory_log.append_entry("user_message", payload, "2026-01-02T03:04:05Z")

    state = memory_log.load_summary_state()
    assert state.unsummarized_entries[0].payload == payload


def test_crlf_and_cr_line_endings_normalize_to_lf(memory_log):
    memory_log.append_entry("user_message", "one\r\ntwo\rthree\nfour", "ts")

    assert memory_log.load_summary_state().unsummarized_entries[0].payload == (
        "one\ntwo\nthree\nfour"
    )


def test_large_unicode_multiline_payload_round_trip(memory_log):
    payload = "🍣 start\\n literal\n" + ("x🍣\\n\n" * 2_000) + "end"
    memory_log.append_entry("user_message", payload, "ts")

    assert memory_log.load_summary_state().unsummarized_entries[0].payload == payload


def test_html_entities_and_empty_payloads_round_trip(memory_log):
    payloads = [
        "&lt;already-encoded&gt; and <raw> &amp;",
        "",
        "   ",
        "0",
    ]
    for index, payload in enumerate(payloads):
        memory_log.append_entry("duplicate_tag", payload, f"ts-{index}")

    entries = memory_log.load_summary_state().unsummarized_entries
    assert [entry.payload for entry in entries] == payloads
    assert [entry.tag for entry in entries] == ["duplicate_tag"] * len(payloads)


def test_write_summary_state_round_trips_entries_in_file_order(memory_log):
    updated_at = datetime(
        2026, 1, 2, 3, 4, 5, 123456, tzinfo=timezone(timedelta(hours=-5))
    )
    entries = [
        LogEntry(
            tag="user_message",
            payload="newer first unicode 🍣\nwith newline",
            timestamp="2026-01-02T03:04:05+05:30",
        ),
        LogEntry(
            tag="user_message",
            payload="duplicate tag empty next",
            timestamp="2025-01-01T00:00:00Z",
        ),
        LogEntry(tag="user_message", payload="", timestamp=None),
        LogEntry(tag="agent_message", payload="out of order", timestamp="not a date"),
    ]
    state = SummaryState(
        summary_text="summary unicode 🍣\nsecond line <tagged> & entities",
        last_index=0,
        updated_at=updated_at,
        unsummarized_entries=entries,
    )

    memory_log.write_summary_state(state)
    loaded = memory_log.load_summary_state()

    assert loaded.summary_text == state.summary_text
    assert loaded.last_index == 0
    assert loaded.updated_at == updated_at
    assert [(entry.tag, entry.payload, entry.timestamp) for entry in loaded.unsummarized_entries] == [
        (entry.tag, entry.payload, entry.timestamp) for entry in entries
    ]
    assert not log_temp_path(memory_log).exists()


def test_write_summary_state_supports_negative_zero_and_huge_indexes(memory_log):
    for last_index in (-10, 0, 10**30):
        memory_log.write_summary_state(SummaryState(last_index=last_index))
        assert memory_log.load_summary_state().last_index == last_index


def test_write_summary_state_replaces_prior_entries_and_uses_one_line_per_entry(
    memory_log, log_path
):
    memory_log.append_entry("old", "old entry", "old-ts")
    memory_log.write_summary_state(
        SummaryState(
            summary_text="new summary",
            last_index=4,
            unsummarized_entries=[
                LogEntry("kept", "multi\nline", timestamp="2026-01-02T03:04:05Z")
            ],
        )
    )

    loaded = memory_log.load_summary_state()
    assert [(entry.tag, entry.payload) for entry in loaded.unsummarized_entries] == [
        ("kept", "multi\nline")
    ]
    assert "old entry" not in log_path.read_text(encoding="utf-8")
    assert len(log_path.read_text(encoding="utf-8").splitlines()) == 3


def log_temp_path(memory_log):
    return memory_log._path.with_suffix(".tmp")


def test_write_failure_cleans_temporary_file_and_preserves_original(
    memory_log, log_path, monkeypatch
):
    original = log_path.read_bytes()
    temp_path = log_temp_path(memory_log)
    real_replace = Path.replace

    def failing_replace(self, target):
        if self == temp_path and target == log_path:
            raise OSError("simulated replace failure")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", failing_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        memory_log.write_summary_state(SummaryState(summary_text="replacement"))

    assert not temp_path.exists()
    assert log_path.read_bytes() == original


def test_missing_file_loads_empty_state(memory_log, log_path):
    log_path.unlink()
    assert memory_log.load_summary_state() == SummaryState.empty()


def test_invalid_utf8_file_loads_empty_state(log_path):
    log_path.parent.mkdir(parents=True)
    log_path.write_bytes(b"\xff\xfe\x00not utf-8")

    assert WorkingMemoryLog(log_path).load_summary_state() == SummaryState.empty()


def test_legacy_newline_encoding_still_loads(log_path):
    log_path.parent.mkdir(parents=True)
    log_path.write_text(
        '<user_message timestamp="ts">one\\ntwo &lt;three&gt;</user_message>\n',
        encoding="utf-8",
    )

    entry = WorkingMemoryLog(log_path).load_summary_state().unsummarized_entries[0]
    assert entry.payload == "one\ntwo <three>"
    assert entry.timestamp == "ts"


def write_lines(log_path, lines):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_malformed_lines_are_skipped_and_valid_entries_keep_file_order(log_path):
    write_lines(
        log_path,
        [
            "not a tagged line",
            "<broken",
            "<summary_info>not json</summary_info>",
            "<summary_info></summary_info>",
            '<summary_info>{"last_index": "3", "updated_at": "not-a-date"}</summary_info>',
            "<conversation_summary>kept summary</conversation_summary>",
            '<user_message timestamp="2026-01-02T03:04:05+05:30">newer first</user_message>',
            '<user_message timestamp="2025-01-01T00:00:00Z">older second</user_message>',
            "<user_message>unclosed?",
            "<mismatch>bad</other>",
        ],
    )
    memory_log = WorkingMemoryLog(log_path)

    state = memory_log.load_summary_state()

    assert state.summary_text == "kept summary"
    assert state.last_index == -1
    assert state.updated_at is None
    assert [(entry.payload, entry.timestamp) for entry in state.unsummarized_entries] == [
        ("newer first", "2026-01-02T03:04:05+05:30"),
        ("older second", "2025-01-01T00:00:00Z"),
    ]


@pytest.mark.parametrize("malformed_json", ["[]", "null", "true", '"text"'])
def test_non_object_summary_info_json_is_ignored(log_path, malformed_json):
    write_lines(log_path, [f"<summary_info>{malformed_json}</summary_info>"])
    memory_log = WorkingMemoryLog(log_path)

    assert memory_log.load_summary_state() == SummaryState.empty()


def test_summary_info_missing_keys_and_wrong_types_use_defaults(log_path):
    cases = [
        ("{}", -1, None),
        ('{"last_index": null, "updated_at": null}', -1, None),
        ('{"last_index": true, "updated_at": 17}', -1, None),
        ('{"last_index": -3}', -3, None),
    ]
    for payload, expected_index, expected_updated_at in cases:
        write_lines(log_path, [f"<summary_info>{payload}</summary_info>"])
        state = WorkingMemoryLog(log_path).load_summary_state()
        assert state.last_index == expected_index
        assert state.updated_at == expected_updated_at


def test_valid_updated_at_loads_as_datetime(log_path):
    payload = json.dumps(
        {"last_index": 7, "updated_at": "2026-01-02T03:04:05.123456+05:30"}
    )
    write_lines(log_path, [f"<summary_info>{payload}</summary_info>"])

    state = WorkingMemoryLog(log_path).load_summary_state()

    assert state.last_index == 7
    assert state.updated_at == datetime.fromisoformat(
        "2026-01-02T03:04:05.123456+05:30"
    )


def test_render_transcript_escapes_summary_and_payload_without_parsing_timestamps(memory_log):
    state = SummaryState(
        summary_text='summary <b>&"quoted"</b>',
        unsummarized_entries=[
            LogEntry(
                tag="user_message",
                payload='<script>alert("x")</script> & &lt;',
                timestamp="2026-01-02T03:04:05+05:30",
            ),
            LogEntry(tag="wait", payload="opaque timestamp absent"),
        ],
    )

    assert memory_log.render_transcript(state) == (
        '<conversation_summary>summary &lt;b&gt;&amp;"quoted"&lt;/b&gt;</conversation_summary>\n'
        '<user_message timestamp="2026-01-02T03:04:05+05:30">'
        '&lt;script&gt;alert("x")&lt;/script&gt; &amp; &amp;lt;'
        "</user_message>\n"
        "<wait>opaque timestamp absent</wait>"
    )


def test_clear_removes_entries_and_reinitializes_empty_state(memory_log, log_path):
    memory_log.append_entry("user_message", "secret transcript", "ts")
    memory_log.clear()

    assert log_path.exists()
    assert memory_log.load_summary_state() == SummaryState.empty()
    assert memory_log.render_transcript() == ""
    assert "secret transcript" not in log_path.read_text(encoding="utf-8")
    assert not log_temp_path(memory_log).exists()


def test_concurrent_appends_all_persist(memory_log, monkeypatch):
    monkeypatch.setattr(
        working_memory_log, "now_in_user_timezone", lambda fmt: "fixed-clock"
    )
    thread_count = 4
    writes_per_thread = 25
    barrier = threading.Barrier(thread_count + 1)
    errors = []

    def worker(worker_index):
        try:
            barrier.wait()
            for item_index in range(writes_per_thread):
                memory_log.append_entry(
                    "user_message", f"payload-{worker_index}-{item_index}"
                )
        except Exception as exc:  # pragma: no cover - assertion reports it
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(worker_index,))
        for worker_index in range(thread_count)
    ]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join()

    assert errors == []
    entries = memory_log.load_summary_state().unsummarized_entries
    expected = {
        f"payload-{worker_index}-{item_index}"
        for worker_index in range(thread_count)
        for item_index in range(writes_per_thread)
    }
    assert len(entries) == thread_count * writes_per_thread
    assert {entry.payload for entry in entries} == expected
    assert all(entry.timestamp == "fixed-clock" for entry in entries)


def test_concurrent_writes_and_reads_keep_states_consistent(memory_log):
    errors = []

    def writer(writer_index):
        try:
            for version in range(8):
                memory_log.write_summary_state(
                    SummaryState(
                        summary_text=f"summary-{writer_index}-{version}",
                        last_index=version,
                        unsummarized_entries=[
                            LogEntry(
                                "user_message",
                                f"payload-{writer_index}-{version}",
                                timestamp=f"ts-{writer_index}-{version}",
                            )
                        ],
                    )
                )
        except Exception as exc:  # pragma: no cover - assertion reports it
            errors.append(exc)

    def reader():
        try:
            for _ in range(40):
                state = memory_log.load_summary_state()
                if not state.summary_text:
                    continue
                _, writer_index, version = state.summary_text.split("-")
                assert state.last_index == int(version)
                assert len(state.unsummarized_entries) == 1
                entry = state.unsummarized_entries[0]
                assert entry.payload == f"payload-{writer_index}-{version}"
                assert entry.timestamp == f"ts-{writer_index}-{version}"
        except Exception as exc:  # pragma: no cover - assertion reports it
            errors.append(exc)

    threads = [
        threading.Thread(target=writer, args=(0,)),
        threading.Thread(target=writer, args=(1,)),
        threading.Thread(target=reader),
        threading.Thread(target=reader),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    final_state = memory_log.load_summary_state()
    assert final_state.summary_text.startswith("summary-")
    assert not log_temp_path(memory_log).exists()


def reset_factory(monkeypatch):
    monkeypatch.setattr(working_memory_log, "_working_memory_log", None)
    monkeypatch.setattr(working_memory_log, "_tenant_working_memory_logs", {})


def test_factory_returns_one_singleton_in_single_tenant_mode(tmp_path, monkeypatch):
    reset_factory(monkeypatch)
    monkeypatch.delenv("OPENPOKE_MULTI_TENANT", raising=False)
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))

    first = get_working_memory_log()
    second = get_working_memory_log()

    assert first is second
    first.append_entry("user_message", "single tenant", "ts")
    assert "single tenant" in (
        tmp_path / "conversation" / "poke_working_memory.log"
    ).read_text(encoding="utf-8")


def test_factory_returns_isolated_instances_per_tenant(tmp_path, monkeypatch):
    reset_factory(monkeypatch)
    monkeypatch.setenv("OPENPOKE_MULTI_TENANT", "1")
    monkeypatch.setenv("OPENPOKE_DATA_DIR", str(tmp_path))
    provision_tenant("alice")
    provision_tenant("bob")

    with tenant_context("alice") as alice_namespace:
        alice_first = get_working_memory_log()
        alice_second = get_working_memory_log()
        alice_first.append_entry("user_message", "alice memory", "ts")
    with tenant_context("bob") as bob_namespace:
        bob_first = get_working_memory_log()
        bob_first.append_entry("user_message", "bob memory", "ts")

    assert alice_first is alice_second
    assert alice_first is not bob_first
    alice_file = (
        tmp_path / "tenants" / alice_namespace / "conversation" / "poke_working_memory.log"
    )
    bob_file = (
        tmp_path / "tenants" / bob_namespace / "conversation" / "poke_working_memory.log"
    )
    assert "alice memory" in alice_file.read_text(encoding="utf-8")
    assert "bob memory" not in alice_file.read_text(encoding="utf-8")
    assert "bob memory" in bob_file.read_text(encoding="utf-8")
    assert "alice memory" not in bob_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("separator", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_non_newline_separators_survive_append_and_snapshot_rewrite(memory_log, separator):
    payload = f"first{separator}second\nthird" + r"\new"
    memory_log.append_entry("user_message", payload, "fixture-time")
    before = memory_log.load_summary_state()
    assert [entry.payload for entry in before.unsummarized_entries] == [payload]

    before.summary_text = f"summary{separator}continued"
    memory_log.write_summary_state(before)
    after = memory_log.load_summary_state()
    assert after == before
    assert payload in memory_log.render_transcript(after)


def test_legacy_crlf_and_unicode_separator_survive_without_rewriting(log_path):
    log_path.parent.mkdir(parents=True)
    legacy = (
        b'<summary_info>{"last_index": 7}</summary_info>\r\n'
        b'<conversation_summary>one\\ntwo\xe2\x80\xa8three</conversation_summary>\r\n'
        b'<user_message timestamp="fixture">old\xc2\x85entry</user_message>\r\n'
    )
    log_path.write_bytes(legacy)
    memory_log = WorkingMemoryLog(log_path)
    memory_log.append_entry("user_message", r"C:\new\path", "fixture-new")
    state = memory_log.load_summary_state()
    assert state.last_index == 7
    assert state.summary_text == "one\ntwo\u2028three"
    assert [entry.payload for entry in state.unsummarized_entries] == ["old\x85entry", r"C:\new\path"]
    assert log_path.read_bytes().startswith(legacy)
