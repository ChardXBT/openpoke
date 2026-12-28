"""Polling watcher behaviour for owned-thread replies and classifier fallback."""

import asyncio
from datetime import datetime, timedelta, timezone

from server.services.execution.registry import AgentRegistry
from server.services.gmail.importance_watcher import (
    ImportantEmailWatcher,
    owned_open_thread,
    owned_reply_summary,
)
from server.services.gmail.processing import ProcessedEmail
from server.services.gmail.seen_store import GmailSeenStore


def make_email(**overrides):
    values = {
        "id": "message-1",
        "thread_id": "thr_owned",
        "query": "label:INBOX",
        "subject": "Re: Lunch Thursday?",
        "sender": "Alice Chen <alice@example.com>",
        "recipient": "owner@example.com",
        "timestamp": datetime.now(timezone.utc),
        "label_ids": ["INBOX"],
        "clean_text": "12:30 works.",
        "has_attachments": False,
        "attachment_count": 0,
        "attachment_filenames": [],
    }
    values.update(overrides)
    return ProcessedEmail(**values)


def owned_registry(tmp_path, thread_id="thr_owned", *, archived=False, state="waiting_on_others"):
    registry = AgentRegistry(tmp_path / "agents.db")
    record, _ = registry.get_or_create("Lunch with Alice", topic="lunch")
    registry.add_ref(record.id, "thread", thread_id)
    registry.set_state(record.id, state, "waiting for reply")
    if archived:
        registry.set_archived(record.id, True)
    return registry


def poll_with(monkeypatch, tmp_path, emails, *, registry=None, classifier=None):
    store = GmailSeenStore(tmp_path / "seen.json")
    watcher = ImportantEmailWatcher(seen_store=store)
    dispatched = []

    async def capture(summary, email=None):
        dispatched.append((summary, email.id if email else None))

    watcher._dispatch_summary = capture  # type: ignore[method-assign]
    watcher._has_seeded_initial_snapshot = True
    watcher._last_poll_timestamp = datetime.now(timezone.utc) - timedelta(minutes=5)

    monkeypatch.setattr(
        "server.services.gmail.importance_watcher.get_active_gmail_user_id",
        lambda: "owner",
    )
    monkeypatch.setattr(
        "server.services.gmail.importance_watcher.execute_gmail_tool",
        lambda *args, **kwargs: {"messages": []},
    )
    monkeypatch.setattr(
        "server.services.gmail.importance_watcher.parse_gmail_fetch_response",
        lambda *args, **kwargs: (emails, None),
    )
    if registry is not None:
        monkeypatch.setattr(
            "server.services.execution.registry.get_agent_registry",
            lambda: registry,
        )

    classifier_calls = []

    async def fake_classify(email):
        classifier_calls.append(email.id)
        if classifier is None:
            return None
        return classifier(email)

    monkeypatch.setattr(
        "server.services.gmail.importance_watcher.classify_email_importance",
        fake_classify,
    )
    asyncio.run(watcher._poll_once())
    return dispatched, classifier_calls, store


def test_owned_open_thread_detects_waiting_agent(tmp_path, monkeypatch):
    registry = owned_registry(tmp_path)
    monkeypatch.setattr("server.services.execution.registry.get_agent_registry", lambda: registry)
    assert owned_open_thread("thr_owned") is True
    assert owned_open_thread("thr_other") is False
    assert owned_open_thread("") is False
    assert owned_open_thread(None) is False


def test_owned_open_thread_ignores_done_and_archived_agents(tmp_path, monkeypatch):
    done = owned_registry(tmp_path / "done", state="done")
    monkeypatch.setattr("server.services.execution.registry.get_agent_registry", lambda: done)
    assert owned_open_thread("thr_owned") is False

    archived = owned_registry(tmp_path / "archived", archived=True)
    monkeypatch.setattr("server.services.execution.registry.get_agent_registry", lambda: archived)
    assert owned_open_thread("thr_owned") is False


def test_owned_reply_summary_is_stable_and_truncates():
    email = make_email(clean_text="  hello   world  " + ("x" * 300))
    summary = owned_reply_summary(email)
    assert summary.startswith("Alice Chen <alice@example.com> wrote (Re: Lunch Thursday?): hello world")
    assert len(summary) < 400
    empty = owned_reply_summary(make_email(clean_text="", subject="", sender=""))
    assert empty == "Unknown Sender wrote (No Subject): (no readable body)"


def test_owned_thread_reply_surfaces_without_asking_classifier(tmp_path, monkeypatch):
    registry = owned_registry(tmp_path)
    email = make_email()
    dispatched, classifier_calls, store = poll_with(
        monkeypatch, tmp_path, [email], registry=registry, classifier=lambda _email: None
    )
    assert classifier_calls == []
    assert dispatched == [(owned_reply_summary(email), "message-1")]
    assert store.is_seen("message-1")


def test_unowned_mail_still_uses_classifier(tmp_path, monkeypatch):
    registry = owned_registry(tmp_path)
    email = make_email(id="message-2", thread_id="thr_unknown")
    dispatched, classifier_calls, store = poll_with(
        monkeypatch,
        tmp_path,
        [email],
        registry=registry,
        classifier=lambda _email: "please look at this",
    )
    assert classifier_calls == ["message-2"]
    assert dispatched == [("please look at this", "message-2")]
    assert store.is_seen("message-2")


def test_owned_reply_still_surfaces_when_classifier_would_drop_it(tmp_path, monkeypatch):
    registry = owned_registry(tmp_path)
    owned = make_email(id="owned-1")
    other = make_email(id="other-1", thread_id="thr_unknown", subject="Newsletter")
    dispatched, classifier_calls, _store = poll_with(
        monkeypatch,
        tmp_path,
        [owned, other],
        registry=registry,
        classifier=lambda _email: None,
    )
    assert classifier_calls == ["other-1"]
    assert [item[1] for item in dispatched] == ["owned-1"]


def test_missing_thread_id_falls_back_to_classifier(tmp_path, monkeypatch):
    registry = owned_registry(tmp_path)
    email = make_email(thread_id=None)
    dispatched, classifier_calls, _store = poll_with(
        monkeypatch, tmp_path, [email], registry=registry, classifier=lambda _email: "classified"
    )
    assert classifier_calls == ["message-1"]
    assert dispatched == [("classified", "message-1")]
