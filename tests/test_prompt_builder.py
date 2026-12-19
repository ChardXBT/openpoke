import asyncio
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

from server.services.conversation.summarization import summarizer
from server.services.conversation.summarization.prompt_builder import (
    SummaryPrompt,
    build_summarization_prompt,
)
from server.services.conversation.summarization.state import LogEntry, SummaryState


def _user_content(prompt: SummaryPrompt) -> str:
    assert len(prompt.messages) == 1
    assert prompt.messages[0]["role"] == "user"
    return prompt.messages[0]["content"]


def test_summary_prompt_is_frozen_and_stores_messages():
    messages = [{"role": "user", "content": "hello"}]
    prompt = SummaryPrompt(system_prompt="system", messages=messages)

    assert prompt.system_prompt == "system"
    assert prompt.messages == messages
    with pytest.raises(FrozenInstanceError):
        prompt.system_prompt = "changed"


def test_build_summarization_prompt_combines_summary_and_entries():
    prompt = build_summarization_prompt(
        "  Existing facts.  ",
        [
            LogEntry(tag="user_message", payload="  draft the deck email  ", index=0),
            LogEntry(tag="poke_reply", payload="on it", index=2),
        ],
    )

    assert "chief-of-staff memory curator" in prompt.system_prompt
    assert "Rebuild the entire briefing from scratch" in prompt.system_prompt
    content = _user_content(prompt)
    assert content == (
        "Existing memory summary:\n"
        "Existing facts.\n\n"
        "New conversation logs to merge:\n"
        "[0] user message: draft the deck email\n"
        "[2] poke reply: on it"
    )


def test_build_summarization_prompt_includes_entry_timestamp():
    prompt = build_summarization_prompt(
        "",
        [LogEntry(tag="user_message", payload="meet tomorrow at 9", index=1, timestamp="2026-11-20 14:00:00")],
    )

    content = _user_content(prompt)
    assert "[1] user message (2026-11-20 14:00:00): meet tomorrow at 9" in content


def test_build_summarization_prompt_handles_empty_inputs():
    prompt = build_summarization_prompt("", [])

    content = _user_content(prompt)
    assert "Existing memory summary:\nNone" in content
    assert "New conversation logs to merge:\n(no new logs)" in content


@pytest.mark.parametrize("previous_summary", [None, "   \n\t  "])
def test_build_summarization_prompt_treats_missing_or_blank_summary_as_none(previous_summary):
    prompt = build_summarization_prompt(previous_summary, [])

    assert "Existing memory summary:\nNone" in _user_content(prompt)


def test_build_summarization_prompt_marks_empty_payloads():
    prompt = build_summarization_prompt(
        "summary",
        [
            LogEntry(tag="user_message", payload="", index=0),
            LogEntry(tag="poke_reply", payload="  \n  ", index=1),
        ],
    )

    content = _user_content(prompt)
    assert "[0] user message: (empty)" in content
    assert "[1] poke reply: (empty)" in content


def test_build_summarization_prompt_handles_zero_and_negative_indexes():
    prompt = build_summarization_prompt(
        "summary",
        [
            LogEntry(tag="zero", payload="first", index=0),
            LogEntry(tag="unknown_index", payload="unset", index=-1),
        ],
    )

    content = _user_content(prompt)
    assert "[0] zero: first" in content
    assert "[?] unknown index: unset" in content


def test_build_summarization_prompt_preserves_unicode_and_multiline_payloads():
    payload = "café —  🚀\nsecond line"
    prompt = build_summarization_prompt("Résumé déjà existant", [LogEntry(tag="user_message", payload=payload, index=3)])

    content = _user_content(prompt)
    assert "Résumé déjà existant" in content
    assert f"[3] user message: {payload}" in content


def test_build_summarization_prompt_preserves_duplicate_entries_and_input_order():
    entries = [
        LogEntry(tag="user_message", payload="same", index=9),
        LogEntry(tag="user_message", payload="same", index=9),
        LogEntry(tag="user_message", payload="earlier index appears later", index=2),
    ]

    content = _user_content(build_summarization_prompt("summary", entries))

    assert content.index("[9] user message: same") < content.index("[2] user message: earlier index appears later")
    assert content.count("[9] user message: same") == 2


def test_build_summarization_prompt_preserves_large_payload():
    payload = "x" * 20_000
    prompt = build_summarization_prompt("summary", [LogEntry(tag="agent_message", payload=payload, index=4)])

    assert f"[4] agent message: {payload}" in _user_content(prompt)


def test_summarize_conversation_uses_prompt_builder_end_to_end(monkeypatch):
    entries = [("user_message", "2026-11-20 14:00:00", "meet tomorrow at 9")]

    class FakeConversationLog:
        def iter_entries(self):
            return iter(entries)

    class FakeWorkingMemoryLog:
        def __init__(self):
            self.written_state = None

        def load_summary_state(self):
            return SummaryState.empty()

        def write_summary_state(self, state):
            self.written_state = state

    working_memory = FakeWorkingMemoryLog()
    settings = SimpleNamespace(
        summarization_enabled=True,
        conversation_summary_threshold=1,
        conversation_summary_tail_size=0,
        summarizer_model="test-model",
        llm_api_key=None,
    )
    calls = []

    async def fake_request_chat_completion(**kwargs):
        calls.append(kwargs)
        return {"choices": [{"message": {"content": "new summary"}}]}

    monkeypatch.setattr(summarizer, "_resolve_conversation_log", lambda: FakeConversationLog())
    monkeypatch.setattr(summarizer, "get_working_memory_log", lambda: working_memory)
    monkeypatch.setattr(summarizer, "get_settings", lambda: settings)
    monkeypatch.setattr(summarizer, "request_chat_completion", fake_request_chat_completion)

    assert asyncio.run(summarizer.summarize_conversation()) is True

    assert len(calls) == 1
    content = calls[0]["messages"][0]["content"]
    assert "[0] user message (2026-11-20 14:00:00): meet tomorrow at 9" in content
    assert "chief-of-staff memory curator" in calls[0]["system"]
    assert working_memory.written_state is not None
    assert working_memory.written_state.summary_text == "new summary"
    assert working_memory.written_state.last_index == 0
