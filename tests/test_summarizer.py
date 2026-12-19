"""Conversation summarization behaviour at its storage and model boundaries."""

import asyncio
import inspect
from datetime import timedelta
from types import SimpleNamespace

import pytest

import server.services.conversation.log as conversation_log_mod
import server.services.conversation.summarization.summarizer as summarizer_mod
from server.config import Settings
from server.openrouter_client import OpenRouterError
from server.services.conversation.summarization.state import SummaryState
from server.services.conversation.summarization.working_memory_log import WorkingMemoryLog


class FakeConversationLog:
    def __init__(self, entries):
        self.entries = list(entries)

    def iter_entries(self):
        yield from list(self.entries)


def _completion(text):
    return {"choices": [{"message": {"content": text}}]}


def _install_harness(
    tmp_path,
    monkeypatch,
    *,
    threshold=2,
    tail_size=1,
    responder=None,
    use_real_conversation_log=True,
    entries=(),
):
    memory = WorkingMemoryLog(tmp_path / "working-memory.log")
    monkeypatch.setattr(conversation_log_mod.ConversationLog, "_notify_summarization", lambda self: None)
    if use_real_conversation_log:
        monkeypatch.setattr(conversation_log_mod, "_resolve_working_memory_log", lambda: memory)
        conversation_log = conversation_log_mod.ConversationLog(tmp_path / "conversation.log")
        for tag, payload in entries:
            if tag == "agent_message":
                conversation_log.record_agent_message(payload)
            elif tag == "poke_reply":
                conversation_log.record_reply(payload)
            elif tag == "wait":
                conversation_log.record_wait(payload)
            else:
                conversation_log.record_user_message(payload)
    else:
        conversation_log = FakeConversationLog(entries)

    settings = Settings(
        llm_provider="openrouter",
        openrouter_api_key="offline-test-key",
        conversation_summary_threshold=threshold,
        conversation_summary_tail_size=tail_size,
        summarizer_model="test-summarizer-model",
    )
    calls = []

    async def fake_request_chat_completion(**kwargs):
        calls.append(kwargs)
        if responder is not None:
            outcome = responder(kwargs=kwargs, call_count=len(calls), conversation_log=conversation_log)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        return _completion("Updated summary")

    monkeypatch.setattr(summarizer_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(summarizer_mod, "_resolve_conversation_log", lambda: conversation_log)
    monkeypatch.setattr(summarizer_mod, "get_working_memory_log", lambda: memory)
    monkeypatch.setattr(summarizer_mod, "request_chat_completion", fake_request_chat_completion)
    return SimpleNamespace(
        memory=memory,
        conversation_log=conversation_log,
        settings=settings,
        calls=calls,
        memory_path=tmp_path / "working-memory.log",
    )


def _run():
    return asyncio.run(summarizer_mod.summarize_conversation())


def test_summarize_conversation_merges_only_the_due_batch_and_preserves_tail(tmp_path, monkeypatch):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[
            ("user_message", "already summarized"),
            ("user_message", ""),
            ("agent_message", "Meet 小林 tomorrow\nBring café menu"),
            ("poke_reply", "tail context"),
        ],
    )
    harness.memory.write_summary_state(
        SummaryState(summary_text="Previous summary: user likes tea", last_index=0)
    )

    assert _run() is True

    assert len(harness.calls) == 1
    call = harness.calls[0]
    assert call["model"] == "test-summarizer-model"
    assert call["api_key"] == "offline-test-key"
    assert call["system"].startswith("You are the assistant's chief-of-staff memory curator")
    content = call["messages"][0]["content"]
    assert "Previous summary: user likes tea" in content
    assert "[1] user message (" in content and "): (empty)" in content
    assert "[2] agent message (" not in content or "Meet 小林 tomorrow\\nBring café menu" not in content
    assert "Meet 小林 tomorrow\nBring café menu" in content
    assert "already summarized" not in content
    assert "tail context" not in content

    state = harness.memory.load_summary_state()
    assert state.summary_text == "Updated summary"
    assert state.last_index == 2
    assert [entry.payload for entry in state.unsummarized_entries] == ["tail context"]
    assert state.unsummarized_entries[0].timestamp is not None
    assert state.updated_at is not None
    assert state.updated_at.utcoffset() == timedelta(0)


def test_below_threshold_plus_tail_returns_false_without_a_model_call(tmp_path, monkeypatch):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one"), ("user_message", "two")],
        threshold=2,
        tail_size=1,
    )

    assert _run() is False
    assert harness.calls == []
    assert harness.memory.load_summary_state().last_index == -1


def test_empty_log_returns_false_without_a_model_call(tmp_path, monkeypatch):
    harness = _install_harness(tmp_path, monkeypatch, entries=[])

    assert _run() is False
    assert harness.calls == []


@pytest.mark.parametrize("threshold", [0, -3])
def test_zero_and_negative_thresholds_return_false_without_a_model_call(tmp_path, monkeypatch, threshold):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one")],
        threshold=threshold,
        tail_size=0,
    )

    assert _run() is False
    assert harness.calls == []


def test_negative_tail_size_is_treated_as_zero(tmp_path, monkeypatch):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one"), ("user_message", "two")],
        threshold=2,
        tail_size=-20,
    )

    assert _run() is True
    assert len(harness.calls) == 1
    state = harness.memory.load_summary_state()
    assert state.last_index == 1
    assert state.unsummarized_entries == []


def test_huge_unicode_duplicate_and_out_of_order_entries_are_all_sent_in_log_order(tmp_path, monkeypatch):
    huge = "甚" * 20_000
    entries = [
        ("user_message", "2026-01-02 00:00:00", "duplicate"),
        ("agent_message", "2025-12-01 00:00:00", huge),
        ("user_message", "2026-01-01 00:00:00", "duplicate"),
    ]
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=entries,
        threshold=3,
        tail_size=0,
        use_real_conversation_log=False,
    )

    assert _run() is True
    content = harness.calls[0]["messages"][0]["content"]
    assert content.count("duplicate") == 2
    assert huge in content
    assert content.index("[0]") < content.index("[1]") < content.index("[2]")


def test_missing_timestamps_are_preserved_as_absent_in_unsummarized_tail(tmp_path, monkeypatch):
    entries = [
        ("user_message", "", "first"),
        ("agent_message", "", "second"),
        ("poke_reply", "", "tail without timestamp"),
    ]
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=entries,
        threshold=2,
        tail_size=1,
        use_real_conversation_log=False,
    )

    assert _run() is True
    state = harness.memory.load_summary_state()
    assert [entry.payload for entry in state.unsummarized_entries] == ["tail without timestamp"]
    assert state.unsummarized_entries[0].timestamp is None


def test_timeout_is_retried_once_and_second_success_is_written(tmp_path, monkeypatch):
    def responder(**kwargs):
        if kwargs["call_count"] == 1:
            return OpenRouterError("OpenRouter request failed: timeout at 60 seconds")
        return _completion("Recovered summary")

    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one"), ("user_message", "two")],
        threshold=2,
        tail_size=0,
        responder=responder,
    )

    assert _run() is True
    assert len(harness.calls) == 2
    assert harness.memory.load_summary_state().summary_text == "Recovered summary"


@pytest.mark.parametrize(
    "malformed_response",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {}}]},
        {"choices": [{"message": {"content": "   "}}]},
        None,
        [],
        "raw text",
        {"choices": [None]},
        {"choices": [{"message": None}]},
        {"choices": [{"message": {"content": 42}}]},
    ],
)
def test_missing_or_empty_model_content_is_retried_then_raises_without_writing_state(
    tmp_path, monkeypatch, malformed_response
):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one"), ("user_message", "two")],
        threshold=2,
        tail_size=0,
        responder=lambda **kwargs: malformed_response,
    )

    with pytest.raises(OpenRouterError):
        _run()
    assert len(harness.calls) == 2
    state = harness.memory.load_summary_state()
    assert state.summary_text == ""
    assert state.last_index == -1


def test_malformed_working_memory_json_and_lines_are_ignored(tmp_path, monkeypatch):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one"), ("user_message", "two")],
        threshold=2,
        tail_size=0,
    )
    harness.memory_path.write_text(
        '<summary_info>{"last_index": "not-an-int", "updated_at": 9}</summary_info>\n'
        "not-a-memory-line\n"
        '<broken attr="missing-closing"\n',
        encoding="utf-8",
    )

    assert _run() is True
    assert len(harness.calls) == 1
    assert harness.memory.load_summary_state().last_index == 1


def test_malformed_conversation_log_lines_do_not_count_toward_the_threshold(tmp_path, monkeypatch):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one"), ("user_message", "two")],
        threshold=2,
        tail_size=0,
    )
    with harness.conversation_log._path.open("a", encoding="utf-8") as handle:
        handle.write("not-a-conversation-line\n<broken\n")

    assert _run() is True
    assert len(harness.calls) == 1
    content = harness.calls[0]["messages"][0]["content"]
    assert "not-a-conversation-line" not in content
    assert "broken" not in content


def test_entries_appended_during_the_model_call_remain_unsummarized(tmp_path, monkeypatch):
    def responder(**kwargs):
        kwargs["conversation_log"].record_user_message("arrived during summarization")
        return _completion("Summary before late arrival")

    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[
            ("user_message", "first"),
            ("user_message", "second"),
            ("user_message", "tail"),
        ],
        threshold=2,
        tail_size=1,
        responder=responder,
    )

    assert _run() is True
    state = harness.memory.load_summary_state()
    assert state.last_index == 1
    assert [entry.payload for entry in state.unsummarized_entries] == [
        "tail",
        "arrived during summarization",
    ]


def test_concurrent_summarization_runs_leave_a_consistent_state(tmp_path, monkeypatch):
    async def responder(**kwargs):
        await asyncio.sleep(0)
        return _completion(f"Concurrent summary {kwargs['call_count']}")

    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[
            ("user_message", "first"),
            ("user_message", "second"),
            ("user_message", "tail"),
        ],
        threshold=2,
        tail_size=1,
        responder=responder,
    )

    async def run_two():
        return await asyncio.gather(
            summarizer_mod.summarize_conversation(),
            summarizer_mod.summarize_conversation(),
        )

    assert asyncio.run(run_two()) == [True, True]
    assert len(harness.calls) == 2
    state = harness.memory.load_summary_state()
    assert state.summary_text in {"Concurrent summary 1", "Concurrent summary 2"}
    assert state.last_index == 1
    assert [entry.payload for entry in state.unsummarized_entries] == ["tail"]


def test_huge_prior_last_index_means_no_entries_are_due(tmp_path, monkeypatch):
    harness = _install_harness(
        tmp_path,
        monkeypatch,
        entries=[("user_message", "one"), ("user_message", "two")],
        threshold=2,
        tail_size=0,
    )
    harness.memory.write_summary_state(SummaryState(summary_text="future state", last_index=10**12))

    assert _run() is False
    assert harness.calls == []
    assert harness.memory.load_summary_state().summary_text == "future state"
