"""Offline serialization coverage for the email-search task boundary."""

import asyncio
import copy
import json
from datetime import datetime

from server.agents.execution_agent.tasks.search_email import tool as search_tool
from server.config import Settings
from server.services.execution.log_store import ExecutionAgentLogStore


def _tool_call(call_id, name, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _run_search_with_fixture_message(monkeypatch, tmp_path, messages):
    completion_requests = []
    responses = iter([
        {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            _tool_call("search-1", "gmail_fetch_emails", {"query": "invoice", "max_results": 10})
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
                        "tool_calls": [_tool_call("done-1", "return_search_results", {"message_ids": ["m1"]})],
                    }
                }
            ]
        },
    ])

    async def fake_completion(**kwargs):
        completion_requests.append(copy.deepcopy(kwargs))
        return next(responses)

    def fake_gmail_tool(tool_name, user_id, *, arguments):
        assert tool_name == "GMAIL_FETCH_EMAILS"
        assert user_id == "offline-user"
        assert arguments["query"] == "invoice"
        return {"data": {"messages": messages}}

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
    return result, completion_requests


def _fixture_message():
    return {
        "messageId": "m1",
        "threadId": "t1",
        "messageTimestamp": "2026-01-02T03:04:05Z",
        "subject": "Invoice #402 — café ☕",
        "sender": "Bob Stone <bob@example.com>",
        "to": "me@example.com",
        "labelIds": ["INBOX", "IMPORTANT"],
        "textBody": "The invoice total is €42. Please review the attached file.",
        "attachmentList": [{"filename": "invoice-é.pdf"}],
    }


def _search_tool_payload(completion_requests):
    second_request_messages = completion_requests[1]["messages"]
    tool_message = next(message for message in second_request_messages if message.get("tool_call_id") == "search-1")
    return json.loads(tool_message["content"])


def test_search_tool_response_is_structured_json_with_iso_timestamp(monkeypatch, tmp_path):
    result, completion_requests = _run_search_with_fixture_message(monkeypatch, tmp_path, [_fixture_message()])

    assert len(result) == 1
    payload = _search_tool_payload(completion_requests)

    assert payload["status"] == "success"
    assert payload["query"] == "invoice"
    assert payload["result_count"] == 1
    assert "repr" not in payload
    assert len(payload["messages"]) == 1

    message = payload["messages"][0]
    assert message["id"] == "m1"
    assert message["subject"] == "Invoice #402 — café ☕"
    assert message["attachment_filenames"] == ["invoice-é.pdf"]
    assert isinstance(message["timestamp"], str)
    parsed_timestamp = datetime.fromisoformat(message["timestamp"])
    assert parsed_timestamp.tzinfo is not None


def test_final_task_result_is_json_serializable_with_iso_timestamp(monkeypatch, tmp_path):
    result, _completion_requests = _run_search_with_fixture_message(monkeypatch, tmp_path, [_fixture_message()])

    encoded = json.dumps(result)
    decoded = json.loads(encoded)

    assert decoded[0]["id"] == "m1"
    assert isinstance(decoded[0]["timestamp"], str)
    assert datetime.fromisoformat(decoded[0]["timestamp"]).tzinfo is not None


def test_empty_search_result_response_is_structured_json(monkeypatch, tmp_path):
    result, completion_requests = _run_search_with_fixture_message(monkeypatch, tmp_path, [])

    assert result == []
    payload = _search_tool_payload(completion_requests)
    assert payload["status"] == "success"
    assert payload["result_count"] == 0
    assert payload["messages"] == []
