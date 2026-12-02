"""Malformed model payloads fail closed in the email-search orchestrator."""

import asyncio

import pytest

from server.config import Settings
from server.agents.execution_agent.tasks.search_email import tool as search_tool


MALFORMED_RESPONSES = [
    pytest.param(None, id="top-level-null"),
    pytest.param([], id="top-level-list"),
    pytest.param("raw text", id="top-level-scalar"),
    pytest.param({}, id="missing-choices"),
    pytest.param({"choices": None}, id="null-choices"),
    pytest.param({"choices": []}, id="empty-choices"),
    pytest.param({"choices": "raw text"}, id="scalar-choices"),
    pytest.param({"choices": [None]}, id="null-choice"),
    pytest.param({"choices": [{"message": None}]}, id="null-message"),
    pytest.param({"choices": [{"message": "raw text"}]}, id="scalar-message"),
    pytest.param({"choices": [{"message": {}}]}, id="empty-message"),
    pytest.param({"choices": [{"message": {"content": None}}]}, id="null-content-without-tool-calls"),
    pytest.param({"choices": [{"message": {"tool_calls": []}}]}, id="empty-tool-calls-without-content"),
    pytest.param({"choices": [{"message": {"content": 42}}]}, id="numeric-content"),
    pytest.param({"choices": [{"message": {"content": True}}]}, id="boolean-content"),
    pytest.param({"choices": [{"message": {"content": []}}]}, id="list-content"),
    pytest.param({"choices": [{"message": {"content": {}}}]}, id="object-content"),
    pytest.param({"choices": [{"message": {"content": "", "tool_calls": "raw text"}}]}, id="scalar-tool-calls"),
    pytest.param({"choices": [{"message": {"content": "", "tool_calls": [None]}}]}, id="null-tool-call"),
]


@pytest.mark.parametrize("malformed_response", MALFORMED_RESPONSES)
def test_task_email_search_malformed_model_response_fails_closed(monkeypatch, malformed_response):
    calls = []

    async def fake_completion(**kwargs):
        calls.append(kwargs)
        return malformed_response

    monkeypatch.setattr(search_tool, "get_active_gmail_user_id", lambda: "offline-user")
    monkeypatch.setattr(
        search_tool,
        "get_settings",
        lambda: Settings(openrouter_api_key="offline-test-key", llm_provider="openrouter"),
    )
    monkeypatch.setattr(search_tool, "request_chat_completion", fake_completion)

    result = asyncio.run(search_tool.task_email_search("find invoice emails"))

    assert isinstance(result, dict)
    assert result["error"].startswith("Email search failed: LLM response malformed")
    assert len(calls) == 1
