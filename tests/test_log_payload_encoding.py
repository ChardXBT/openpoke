import pytest

import server.services.conversation.log as conversation_log_module
import server.services.execution.log_store as execution_log_module
from server.services.conversation.log import ConversationLog
from server.services.execution.log_store import ExecutionAgentLogStore


class NoopWorkingMemoryLog:
    def append_entry(self, tag, payload, timestamp=None):
        pass

    def clear(self):
        pass


@pytest.fixture()
def conversation_log(tmp_path, monkeypatch):
    monkeypatch.setattr(
        conversation_log_module,
        "_resolve_working_memory_log",
        lambda: NoopWorkingMemoryLog(),
    )
    log = ConversationLog(tmp_path / "conversation.log")
    monkeypatch.setattr(log, "_notify_summarization", lambda: None)
    return log


def test_conversation_payload_codec_round_trips_literal_backslash_n_and_newlines():
    payloads = [
        "C:\\new\\path",
        "first line\nsecond line",
        "C:\\new\\path\nreal newline",
        "literal \\n next to unicode 🍣 and markup <tag>&amp;",
        "",
    ]

    for payload in payloads:
        encoded = conversation_log_module._encode_payload(payload)
        assert "\n" not in encoded
        assert conversation_log_module._decode_payload(encoded) == payload


def test_execution_payload_codec_round_trips_literal_backslash_n_and_newlines():
    payloads = [
        "C:\\new\\path",
        "first line\nsecond line",
        "C:\\new\\path\nreal newline",
        "literal \\n next to unicode 🍣 and markup <tag>&amp;",
        "",
    ]

    for payload in payloads:
        encoded = execution_log_module._encode_payload(payload)
        assert "\n" not in encoded
        assert execution_log_module._decode_payload(encoded) == payload


def test_payload_codecs_normalize_crlf_and_cr_to_lf():
    payload = "one\r\ntwo\rthree\nfour"
    expected = "one\ntwo\nthree\nfour"

    assert conversation_log_module._decode_payload(
        conversation_log_module._encode_payload(payload)
    ) == expected
    assert execution_log_module._decode_payload(
        execution_log_module._encode_payload(payload)
    ) == expected


def test_conversation_log_round_trips_windows_path_and_real_newlines(conversation_log):
    payload = "C:\\new\\path\nfirst real newline\nC:\\next\\path"
    conversation_log.record_user_message(payload)

    entries = list(conversation_log.iter_entries())
    assert [(tag, payload_out) for tag, _timestamp, payload_out in entries] == [
        ("user_message", payload)
    ]


def test_execution_log_round_trips_windows_path_and_real_newlines(tmp_path):
    store = ExecutionAgentLogStore(tmp_path)
    payload = "C:\\new\\path\nfirst real newline\nC:\\next\\path"
    store.record_request("Test Agent", payload)

    entries = list(store.iter_entries("Test Agent"))
    assert [(tag, payload_out) for tag, _timestamp, payload_out in entries] == [
        ("agent_request", payload)
    ]


def test_conversation_log_legacy_newline_encoded_entries_still_load_as_multiline(
    tmp_path, monkeypatch
):
    path = tmp_path / "conversation.log"
    path.write_text(
        '<user_message timestamp="ts">one\\ntwo &lt;three&gt;</user_message>\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        conversation_log_module,
        "_resolve_working_memory_log",
        lambda: NoopWorkingMemoryLog(),
    )

    entries = list(ConversationLog(path).iter_entries())
    assert entries == [("user_message", "ts", "one\ntwo <three>")]


def test_execution_log_legacy_newline_encoded_entries_still_load_as_multiline(tmp_path):
    store = ExecutionAgentLogStore(tmp_path)
    store._log_path("legacy").write_text(
        '<agent_request timestamp="ts">one\\ntwo &lt;three&gt;</agent_request>\n',
        encoding="utf-8",
    )

    entries = list(store.iter_entries("legacy"))
    assert entries == [("agent_request", "ts", "one\ntwo <three>")]


def test_large_literal_backslash_payload_round_trips_in_both_codecs():
    payload = "🍣 start\\n literal\n" + ("x🍣\\n\n" * 2_000) + "end"

    assert conversation_log_module._decode_payload(
        conversation_log_module._encode_payload(payload)
    ) == payload
    assert execution_log_module._decode_payload(
        execution_log_module._encode_payload(payload)
    ) == payload


@pytest.mark.parametrize("separator", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_conversation_record_preserves_non_newline_separators(conversation_log, separator):
    payload = f"first{separator}second\nthird" + r"\new"
    conversation_log.record_user_message(payload)
    conversation_log.record_user_message("next record")
    assert [value for _, _, value in conversation_log.iter_entries()] == [payload, "next record"]


@pytest.mark.parametrize("separator", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_execution_record_preserves_non_newline_separators(tmp_path, separator):
    store = ExecutionAgentLogStore(tmp_path)
    payload = f"first{separator}second\nthird" + r"\new"
    store.record_request("fixture", payload)
    store.record_request("fixture", "next record")
    assert [value for _, _, value in store.iter_entries("fixture")] == [payload, "next record"]


def test_mixed_legacy_crlf_and_new_conversation_records(conversation_log):
    legacy = b"<user_message>line1\\nline2 &amp;\xe2\x80\xa8more</user_message>\r\n"
    conversation_log._path.write_bytes(legacy)
    recent = r"C:\new\path"
    conversation_log.record_user_message(recent)
    assert [value for _, _, value in conversation_log.iter_entries()] == ["line1\nline2 &\u2028more", recent]
    assert conversation_log._path.read_bytes().startswith(legacy)


def test_mixed_legacy_crlf_and_new_execution_records(tmp_path):
    store = ExecutionAgentLogStore(tmp_path)
    path = store._log_path("fixture")
    legacy = b"<request>line1\\nline2 &amp;\xe2\x80\xa8more</request>\r\n"
    path.write_bytes(legacy)
    recent = r"C:\new\path"
    store.record_request("fixture", recent)
    assert [value for _, _, value in store.iter_entries("fixture")] == ["line1\nline2 &\u2028more", recent]
    assert path.read_bytes().startswith(legacy)
