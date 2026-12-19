import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import server.services.gmail.importance_classifier as classifier
from server.openrouter_client import OpenRouterError
from server.services.gmail.importance_classifier import classify_email_importance
from server.services.gmail.processing import ProcessedEmail


def make_email(**overrides):
    values = {
        "id": "message-1",
        "thread_id": "thread-1",
        "query": "in:inbox",
        "subject": "Interview time changed",
        "sender": "Ada Lovelace <ada@example.com>",
        "recipient": "owner@example.com",
        "timestamp": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        "label_ids": ["INBOX"],
        "clean_text": "Can you confirm the new time?",
        "has_attachments": False,
        "attachment_count": 0,
        "attachment_filenames": [],
    }
    values.update(overrides)
    return ProcessedEmail(**values)


def tool_response(arguments, *, tool_name="mark_email_importance", as_object=False):
    raw_arguments = arguments if as_object else json.dumps(arguments)
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "type": "function",
                            "function": {"name": tool_name, "arguments": raw_arguments},
                        }
                    ]
                }
            }
        ]
    }


def install_fake_completion(monkeypatch, response=None, error=None, *, api_key="test-api-key"):
    calls = []

    async def fake_completion(**kwargs):
        calls.append(kwargs)
        if error is not None:
            raise error
        return response

    monkeypatch.setattr(
        classifier,
        "get_settings",
        lambda: SimpleNamespace(llm_api_key=api_key, email_classifier_model="test-model"),
    )
    monkeypatch.setattr(classifier, "request_chat_completion", fake_completion)
    return calls


def classify(email):
    return asyncio.run(classify_email_importance(email))


def test_missing_api_key_skips_request_and_returns_none(monkeypatch):
    calls = install_fake_completion(monkeypatch, tool_response({"important": True, "summary": "summary"}), api_key=None)

    assert classify(make_email()) is None
    assert calls == []


def test_important_tool_call_returns_stripped_summary_and_sends_full_email_payload(monkeypatch):
    email = make_email(
        subject="Café interview — time changed",
        sender="Zoë <zoe@example.com>",
        timestamp=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=-5))),
        label_ids=["INBOX", "IMPORTANT"],
        clean_text="Bonjour — please confirm before 15:00.",
        has_attachments=True,
        attachment_filenames=["agenda.pdf"],
    )
    response = tool_response({"important": True, "summary": "  Zoë moved the interview.  "})
    calls = install_fake_completion(monkeypatch, response)

    assert classify(email) == "Zoë moved the interview."
    assert len(calls) == 1
    call = calls[0]
    assert call["model"] == "test-model"
    assert call["api_key"] == "test-api-key"
    assert call["system"] == classifier._SYSTEM_PROMPT
    assert call["tools"] == [classifier._TOOL_SCHEMA]
    payload = call["messages"][0]["content"]
    assert "Sender: Zoë <zoe@example.com>" in payload
    assert "Recipient: owner@example.com" in payload
    assert "Subject: Café interview — time changed" in payload
    assert "Received (user timezone): 2026-01-02T03:04:05-05:00" in payload
    assert "Thread ID: thread-1" in payload
    assert "Labels: INBOX, IMPORTANT" in payload
    assert "Has attachments: Yes" in payload
    assert "Attachment filenames: agenda.pdf" in payload
    assert "Cleaned Body:\nBonjour — please confirm before 15:00." in payload


def test_unimportant_tool_call_returns_none(monkeypatch):
    install_fake_completion(monkeypatch, tool_response({"important": False, "summary": "routine newsletter"}))

    assert classify(make_email()) is None


def test_empty_body_and_missing_optional_fields_are_formatted_safely(monkeypatch):
    response = tool_response({"important": False})
    calls = install_fake_completion(monkeypatch, response)
    email = make_email(thread_id=None, label_ids=[], clean_text="", attachment_filenames=[])

    assert classify(email) is None
    payload = calls[0]["messages"][0]["content"]
    assert "Thread ID: None" in payload
    assert "Labels: None" in payload
    assert "Has attachments: No" in payload
    assert "Attachment filenames: None" in payload
    assert payload.endswith("Cleaned Body:\n(empty body)")


def test_duplicate_labels_and_attachment_names_are_preserved_in_order(monkeypatch):
    response = tool_response({"important": False})
    calls = install_fake_completion(monkeypatch, response)
    email = make_email(
        label_ids=["INBOX", "INBOX", "CUSTOM"],
        has_attachments=True,
        attachment_filenames=["same.pdf", "same.pdf", "unicode-é.pdf"],
    )

    assert classify(email) is None
    payload = calls[0]["messages"][0]["content"]
    assert "Labels: INBOX, INBOX, CUSTOM" in payload
    assert "Attachment filenames: same.pdf, same.pdf, unicode-é.pdf" in payload


def test_huge_unicode_body_is_passed_to_the_boundary_without_local_io(monkeypatch):
    huge_body = "é" * 20000 + "\nfinal line"
    response = tool_response({"important": False})
    calls = install_fake_completion(monkeypatch, response)

    assert classify(make_email(clean_text=huge_body)) is None
    content = calls[0]["messages"][0]["content"]
    assert huge_body in content


def test_arguments_may_arrive_as_decoded_object(monkeypatch):
    response = tool_response({"important": True, "summary": "Object arguments"}, as_object=True)
    install_fake_completion(monkeypatch, response)

    assert classify(make_email()) == "Object arguments"


@pytest.mark.parametrize("raw_arguments", ["not-json", "{", json.dumps(["important"]), 42, None, ""])
def test_invalid_or_missing_tool_arguments_fail_closed(monkeypatch, raw_arguments):
    response = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {"function": {"name": "mark_email_importance", "arguments": raw_arguments}}
                    ]
                }
            }
        ]
    }
    install_fake_completion(monkeypatch, response)

    assert classify(make_email()) is None


@pytest.mark.parametrize("important", ["false", "true", 1, 0])
def test_non_boolean_important_values_fail_closed(monkeypatch, important):
    response = tool_response({"important": important, "summary": "should not surface"})
    install_fake_completion(monkeypatch, response)

    assert classify(make_email()) is None


@pytest.mark.parametrize("summary", [None, "", "   ", 42, ["summary"]])
def test_important_result_without_a_nonempty_string_summary_fails_closed(monkeypatch, summary):
    response = tool_response({"important": True, "summary": summary})
    install_fake_completion(monkeypatch, response)

    assert classify(make_email()) is None


@pytest.mark.parametrize("response", [None, [], "", 0, {"choices": None}, {"choices": []}, {"choices": [{}]}])
def test_malformed_completion_response_shapes_do_not_raise(monkeypatch, response):
    install_fake_completion(monkeypatch, response)

    assert classify(make_email()) is None


@pytest.mark.parametrize(
    "tool_calls",
    [
        None,
        "not-a-list",
        {"function": {"name": "mark_email_importance", "arguments": "{}"}},
        [None],
        [{}],
        [{"function": None}],
        [{"function": {"name": "mark_email_importance"}}],
    ],
)
def test_malformed_tool_call_shapes_do_not_raise(monkeypatch, tool_calls):
    install_fake_completion(monkeypatch, {"choices": [{"message": {"tool_calls": tool_calls}}]})

    assert classify(make_email()) is None


def test_unrelated_tool_calls_are_ignored_until_the_classifier_tool(monkeypatch):
    response = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {"function": {"name": "other_tool", "arguments": json.dumps({"important": True})}},
                        {
                            "function": {
                                "name": "mark_email_importance",
                                "arguments": json.dumps({"important": True, "summary": "right tool"}),
                            }
                        },
                    ]
                }
            }
        ]
    }
    install_fake_completion(monkeypatch, response)

    assert classify(make_email()) == "right tool"


def test_openrouter_error_returns_none(monkeypatch):
    install_fake_completion(monkeypatch, error=OpenRouterError("rate limited"))

    assert classify(make_email()) is None


def test_timeout_or_unexpected_boundary_error_returns_none(monkeypatch):
    install_fake_completion(monkeypatch, error=TimeoutError("request timed out"))

    assert classify(make_email()) is None


def test_concurrent_classification_calls_do_not_share_response_state(monkeypatch):
    response = tool_response({"important": True, "summary": " concurrent "})
    calls = install_fake_completion(monkeypatch, response)

    async def run_many():
        return await asyncio.gather(*(classify_email_importance(make_email(id=f"m-{i}")) for i in range(10)))

    assert asyncio.run(run_many()) == ["concurrent"] * 10
    assert len(calls) == 10
