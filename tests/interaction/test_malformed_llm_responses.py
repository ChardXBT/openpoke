"""Malformed model payloads fail closed instead of crashing or becoming empty replies."""

import asyncio
import json

import pytest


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
def test_interaction_turn_with_malformed_model_response_fails_closed(routing, monkeypatch, malformed_response):
    calls = []

    async def fake_completion(**kwargs):
        calls.append(kwargs)
        return malformed_response

    monkeypatch.setattr(routing.runtime_mod, "request_chat_completion", fake_completion)
    result = asyncio.run(routing.runtime_mod.InteractionAgentRuntime().execute("hello"))

    assert not result.success
    assert result.error.startswith("LLM response malformed")
    assert result.response == ""
    assert len(calls) == 1
    assert routing.chat.entries == [("user", "hello")]


@pytest.mark.parametrize("content", ["", "   "])
def test_empty_assistant_content_without_a_user_message_fails_closed(routing, monkeypatch, content):
    async def fake_completion(**kwargs):
        return {"choices": [{"message": {"content": content}}]}

    monkeypatch.setattr(routing.runtime_mod, "request_chat_completion", fake_completion)
    result = asyncio.run(routing.runtime_mod.InteractionAgentRuntime().execute("hello"))

    assert not result.success
    assert result.error == "LLM response malformed: empty assistant content"


def test_null_content_is_accepted_when_tool_calls_are_present(routing, monkeypatch):
    script = iter([
        {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "send_message_to_user",
                                    "arguments": json.dumps({"message": "working on it"}),
                                },
                            }
                        ],
                    }
                }
            ]
        },
        {"choices": [{"message": {"content": ""}}]},
    ])

    async def fake_completion(**kwargs):
        return next(script)

    monkeypatch.setattr(routing.runtime_mod, "request_chat_completion", fake_completion)
    result = asyncio.run(routing.runtime_mod.InteractionAgentRuntime().execute("hello"))

    assert result.success
    assert result.response == "working on it"
