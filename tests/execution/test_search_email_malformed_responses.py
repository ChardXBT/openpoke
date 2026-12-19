"""Malformed model payloads fail closed in the email-search orchestrator."""

import asyncio
import json

import pytest

from server.config import Settings
from server.agents.execution_agent.tasks.search_email import tool as search_tool
from server.services.execution.log_store import ExecutionAgentLogStore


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
    pytest.param({"choices": [{"message": {"content": "", "tool_calls": [{}]}}]}, id="missing-tool-function"),
    pytest.param({"choices": [{"message": {"content": "", "tool_calls": [{"function": None}]}}]}, id="null-tool-function"),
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


@pytest.mark.parametrize("content", ["", "   ", "I found nothing"])
def test_task_email_search_without_completion_tool_fails_closed(monkeypatch, content):
    async def fake_completion(**kwargs):
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(search_tool, "get_active_gmail_user_id", lambda: "offline-user")
    monkeypatch.setattr(
        search_tool,
        "get_settings",
        lambda: Settings(openrouter_api_key="offline-test-key", llm_provider="openrouter"),
    )
    monkeypatch.setattr(search_tool, "request_chat_completion", fake_completion)

    result = asyncio.run(search_tool.task_email_search("find invoice emails"))

    assert result == {
        "error": "Email search failed: LLM response malformed: search ended without return_search_results"
    }


def test_task_email_search_valid_completion_flow_returns_selected_email(monkeypatch, tmp_path):
    def tool_call(call_id, name, arguments):
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }

    responses = iter([
        {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            tool_call("search-1", "gmail_fetch_emails", {"query": "invoice", "max_results": 10})
                        ],
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [tool_call("done-1", "return_search_results", {"message_ids": ["m1"]})],
                    }
                }
            ]
        },
    ])

    async def fake_completion(**kwargs):
        return next(responses)

    def fake_gmail_tool(tool_name, user_id, *, arguments):
        assert tool_name == "GMAIL_FETCH_EMAILS"
        assert user_id == "offline-user"
        assert arguments["query"] == "invoice"
        return {
            "data": {
                "messages": [
                    {
                        "messageId": "m1",
                        "threadId": "t1",
                        "messageTimestamp": "2026-01-02T03:04:05Z",
                        "subject": "Invoice #402",
                        "sender": "Bob <bob@example.com>",
                        "to": "me@example.com",
                        "labelIds": ["INBOX"],
                        "textBody": "The invoice is attached.",
                        "attachmentList": [],
                    }
                ]
            }
        }

    monkeypatch.setattr(search_tool, "get_active_gmail_user_id", lambda: "offline-user")
    monkeypatch.setattr(
        search_tool,
        "get_settings",
        lambda: Settings(openrouter_api_key="offline-test-key", llm_provider="openrouter"),
    )
    monkeypatch.setattr(search_tool, "request_chat_completion", fake_completion)
    monkeypatch.setattr(search_tool, "execute_gmail_tool", fake_gmail_tool)
    monkeypatch.setattr(search_tool, "get_execution_agent_logs", lambda: ExecutionAgentLogStore(tmp_path / "logs"))

    result = asyncio.run(search_tool.task_email_search("find invoice emails"))

    assert len(result) == 1
    assert result[0]["id"] == "m1"
    assert result[0]["subject"] == "Invoice #402"
    assert result[0]["clean_text"] == "The invoice is attached."
