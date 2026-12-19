import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from server.agents.execution_agent.tasks.search_email.schemas import (
    COMPLETE_TOOL_NAME,
    TASK_TOOL_NAME,
    EmailSearchToolResult,
    GmailSearchEmail,
    TaskEmailSearchPayload,
    get_completion_schema,
    get_schemas,
)


def _email_kwargs(**overrides):
    data = {
        "id": "msg-1",
        "thread_id": "thread-1",
        "query": "from:alice receipts",
        "subject": "Receipt for café order 🚀",
        "sender": "Alice <alice@example.com>",
        "recipient": "bob@example.com",
        "timestamp": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        "label_ids": ["INBOX", "IMPORTANT", "INBOX"],
        "clean_text": "Here is your receipt.\nThanks — Alice",
        "has_attachments": True,
        "attachment_count": 2,
        "attachment_filenames": ["receipt.pdf", "receipt.pdf"],
    }
    data.update(overrides)
    return data


def _email(**overrides):
    return GmailSearchEmail(**_email_kwargs(**overrides))


def test_gmail_search_email_preserves_normal_unicode_and_duplicate_values():
    email = _email()

    assert email.id == "msg-1"
    assert email.thread_id == "thread-1"
    assert email.query == "from:alice receipts"
    assert email.subject == "Receipt for café order 🚀"
    assert email.sender == "Alice <alice@example.com>"
    assert email.recipient == "bob@example.com"
    assert email.timestamp == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert email.label_ids == ["INBOX", "IMPORTANT", "INBOX"]
    assert email.clean_text == "Here is your receipt.\nThanks — Alice"
    assert email.has_attachments is True
    assert email.attachment_count == 2
    assert email.attachment_filenames == ["receipt.pdf", "receipt.pdf"]


def test_gmail_search_email_defaults_optional_fields():
    email = GmailSearchEmail(
        id="msg-defaults",
        query="in:anywhere",
        subject="",
        sender="",
        recipient="",
        timestamp=datetime(2026, 1, 1),
        clean_text="",
    )

    assert email.thread_id is None
    assert email.label_ids == []
    assert email.has_attachments is False
    assert email.attachment_count == 0
    assert email.attachment_filenames == []


@pytest.mark.parametrize("missing", ["id", "query", "subject", "sender", "recipient", "timestamp", "clean_text"])
def test_gmail_search_email_rejects_missing_required_keys(missing):
    data = _email_kwargs()
    del data[missing]

    with pytest.raises(ValidationError):
        GmailSearchEmail(**data)


@pytest.mark.parametrize("field", ["id", "query", "subject", "sender", "recipient", "timestamp", "clean_text"])
def test_gmail_search_email_rejects_none_for_required_fields(field):
    with pytest.raises(ValidationError):
        _email(**{field: None})


@pytest.mark.parametrize("field", ["id", "query", "subject", "sender", "recipient", "clean_text"])
def test_gmail_search_email_accepts_empty_strings(field):
    email = _email(**{field: ""})

    assert getattr(email, field) == ""


@pytest.mark.parametrize("count", [0, 10**20])
def test_gmail_search_email_accepts_zero_and_huge_attachment_counts(count):
    email = _email(attachment_count=count)

    assert email.attachment_count == count


@pytest.mark.parametrize("count", [-1, -(10**20)])
def test_gmail_search_email_rejects_negative_attachment_counts(count):
    with pytest.raises(ValidationError):
        _email(attachment_count=count)


def test_gmail_search_email_preserves_huge_clean_text():
    clean_text = "x" * 100_000

    email = _email(clean_text=clean_text)

    assert email.clean_text == clean_text


def test_gmail_search_email_list_defaults_are_independent():
    first = _email(label_ids=["one"], attachment_filenames=["a"])
    second = GmailSearchEmail(
        id="second",
        query="q",
        subject="s",
        sender="a",
        recipient="b",
        timestamp=datetime(2026, 1, 1),
        clean_text="x",
    )
    third = GmailSearchEmail(
        id="third",
        query="q",
        subject="s",
        sender="a",
        recipient="b",
        timestamp=datetime(2026, 1, 1),
        clean_text="x",
    )

    second.label_ids.append("mutated")
    second.attachment_filenames.append("mutated.pdf")

    assert first.label_ids == ["one"]
    assert third.label_ids == []
    assert third.attachment_filenames == []


def test_gmail_search_email_rejects_none_items_in_string_lists():
    with pytest.raises(ValidationError):
        _email(label_ids=[None])
    with pytest.raises(ValidationError):
        _email(attachment_filenames=[None])


def test_gmail_search_email_parses_iso_timestamps_with_z_and_offsets():
    zulu = _email(timestamp="2026-01-02T03:04:05Z")
    offset = _email(timestamp="2026-01-02T03:04:05-05:30")

    assert zulu.timestamp.utcoffset() == timedelta(0)
    assert offset.timestamp.utcoffset() == timedelta(hours=-5, minutes=-30)


@pytest.mark.parametrize("timestamp", ["", "not-a-date", "2026-99-99T99:99:99Z"])
def test_gmail_search_email_rejects_malformed_timestamps(timestamp):
    with pytest.raises(ValidationError):
        _email(timestamp=timestamp)


def test_gmail_search_email_ignores_extra_fields_and_is_frozen():
    email = _email(unexpected="ignored")

    assert not hasattr(email, "unexpected")
    with pytest.raises(ValidationError):
        email.id = "changed"


def test_gmail_search_email_json_mode_is_json_serializable():
    email = _email()

    dumped = email.model_dump(mode="json")

    assert dumped["timestamp"] == "2026-01-02T03:04:05Z"
    json.dumps(dumped, ensure_ascii=False)


def test_email_search_tool_result_success_payload_with_messages():
    email = _email()

    result = EmailSearchToolResult(
        status="success",
        query="from:alice",
        result_count=1,
        next_page_token="next-α",
        messages=[email],
    )

    assert result.status == "success"
    assert result.query == "from:alice"
    assert result.result_count == 1
    assert result.next_page_token == "next-α"
    assert result.messages == [email]
    assert result.error is None


def test_email_search_tool_result_error_payload_defaults_messages():
    result = EmailSearchToolResult(status="error", query="", error="Gmail failed — café 🚀")

    assert result.status == "error"
    assert result.query == ""
    assert result.error == "Gmail failed — café 🚀"
    assert result.result_count is None
    assert result.next_page_token is None
    assert result.messages == []


def test_email_search_tool_result_rejects_missing_or_invalid_status():
    with pytest.raises(ValidationError):
        EmailSearchToolResult()
    with pytest.raises(ValidationError):
        EmailSearchToolResult(status="partial")


@pytest.mark.parametrize("count", [0, 10**20])
def test_email_search_tool_result_accepts_zero_and_huge_result_counts(count):
    result = EmailSearchToolResult(status="success", result_count=count)

    assert result.result_count == count


@pytest.mark.parametrize("count", [-1, -(10**20)])
def test_email_search_tool_result_rejects_negative_result_counts(count):
    with pytest.raises(ValidationError):
        EmailSearchToolResult(status="success", result_count=count)


@pytest.mark.parametrize("count", [1.5, float("inf"), float("nan")])
def test_email_search_tool_result_rejects_non_integral_result_counts(count):
    with pytest.raises(ValidationError):
        EmailSearchToolResult(status="success", result_count=count)


def test_email_search_tool_result_rejects_none_or_malformed_messages():
    with pytest.raises(ValidationError):
        EmailSearchToolResult(status="success", messages=None)
    with pytest.raises(ValidationError):
        EmailSearchToolResult(status="success", messages=[{"id": "missing-required-fields"}])


def test_email_search_tool_result_preserves_duplicate_messages_in_order():
    first = _email(id="same")
    second = _email(id="same")

    result = EmailSearchToolResult(status="success", messages=[first, second])

    assert result.messages == [first, second]


def test_email_search_tool_result_json_mode_serializes_nested_messages():
    result = EmailSearchToolResult(status="success", messages=[_email()])

    dumped = result.model_dump(mode="json", exclude_none=True)

    assert dumped["messages"][0]["timestamp"] == "2026-01-02T03:04:05Z"
    json.dumps(dumped, ensure_ascii=False)


def test_task_email_search_payload_preserves_emails_duplicates_and_order():
    first = _email(id="first")
    duplicate = _email(id="first")
    last = _email(id="last")

    payload = TaskEmailSearchPayload(emails=[first, duplicate, last])

    assert payload.emails == [first, duplicate, last]


def test_task_email_search_payload_accepts_empty_email_list():
    assert TaskEmailSearchPayload(emails=[]).emails == []


@pytest.mark.parametrize("emails", [None, [None], [{"id": "missing-required-fields"}]])
def test_task_email_search_payload_rejects_missing_or_malformed_emails(emails):
    with pytest.raises(ValidationError):
        TaskEmailSearchPayload(emails=emails)


def test_task_email_search_payload_requires_emails_and_forbids_extra_keys():
    with pytest.raises(ValidationError):
        TaskEmailSearchPayload()
    with pytest.raises(ValidationError):
        TaskEmailSearchPayload(emails=[], unexpected=True)


def test_task_email_search_payload_is_frozen_and_json_serializable():
    payload = TaskEmailSearchPayload(emails=[_email()])

    with pytest.raises(ValidationError):
        payload.emails = []
    json.dumps(payload.model_dump(mode="json"), ensure_ascii=False)


def test_get_schemas_returns_task_tool_json_schema():
    schemas = get_schemas()

    assert isinstance(schemas, list)
    assert len(schemas) == 1
    schema = schemas[0]
    assert schema["type"] == "function"
    assert schema["function"]["name"] == TASK_TOOL_NAME
    parameters = schema["function"]["parameters"]
    assert parameters["type"] == "object"
    assert list(parameters["properties"]) == ["search_query"]
    assert parameters["properties"]["search_query"]["type"] == "string"
    assert parameters["required"] == ["search_query"]
    assert parameters["additionalProperties"] is False
    json.dumps(schema)


def test_get_schemas_is_consistent_across_calls():
    assert get_schemas() == get_schemas()


def test_get_completion_schema_returns_json_schema():
    schema = get_completion_schema()

    assert schema["type"] == "function"
    assert schema["function"]["name"] == COMPLETE_TOOL_NAME
    parameters = schema["function"]["parameters"]
    assert parameters["type"] == "object"
    assert list(parameters["properties"]) == ["message_ids"]
    assert parameters["properties"]["message_ids"] == {
        "type": "array",
        "description": "List of Gmail message ids deemed relevant.",
        "items": {"type": "string"},
    }
    assert parameters["required"] == ["message_ids"]
    assert parameters["additionalProperties"] is False
    json.dumps(schema)


def test_get_completion_schema_is_consistent_across_calls():
    assert get_completion_schema() == get_completion_schema()


def test_search_email_schema_is_exposed_through_task_entrypoint():
    from server.agents.execution_agent.tasks import get_task_schemas

    assert get_task_schemas() == get_schemas()
