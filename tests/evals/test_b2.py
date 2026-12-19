from __future__ import annotations

import hashlib
import json
import os
import time
import threading
from collections import Counter

import pytest

from evals.schema import Gold, Scenario, Turn, World, WorldAgent


def _agent(
    agent_id: int,
    name: str,
    topic: str,
    note: str,
    last_active: str,
    refs: list[tuple[str, str]] | None = None,
) -> WorldAgent:
    return WorldAgent(
        id=agent_id,
        name=name,
        topic=topic,
        created_at="2026-11-01T09:00:00Z",
        last_active_at=last_active,
        state="waiting_on_user",
        state_note=note,
        refs=refs or [],
    )


def _world() -> World:
    agents = [
        _agent(
            1,
            "Email to Alice <Q3>",
            "Draft the Q3 deck email for Alice",
            "Q3 deck draft awaits approval",
            "2026-11-20T14:00:00Z",
            [("contact", "alice@acme.com"), ("draft", "d-q3")],
        ),
        _agent(
            2,
            "Tokyo ramen research",
            "Find a quiet ramen restaurant in Tokyo",
            "Shortlist includes the distinctive word yuzu",
            "2026-11-20T13:00:00Z",
            [("subject", "Tokyo dinner")],
        ),
        _agent(
            3,
            "Invoice follow-up",
            "Follow up with Bob about invoice 402",
            "Waiting for Bob's payment date",
            "2026-11-20T12:00:00Z",
            [("thread", "thread-402")],
        ),
        _agent(
            4,
            "Conference travel",
            "Arrange conference travel to Berlin",
            "Hotel options collected",
            "2026-11-19T12:00:00Z",
        ),
    ]
    return World(
        size=len(agents),
        seed=781,
        now="2026-11-20T15:00:00Z",
        contacts=[],
        agents=agents,
    )


def _scenario(
    message: str = "Please find the yuzu ramen shortlist",
    history: list[Turn] | None = None,
) -> Scenario:
    return Scenario(
        id="dev-b2-001",
        family=1,
        split="dev",
        history=history or [],
        message=message,
        event=None,
        gold=Gold(kind="agent", agent_id=2),
        irreversible=False,
    )


def _card_lines(prepared) -> list[str]:
    content = prepared.messages[0]["content"]
    agents_block = content.split("<agents>\n", 1)[1].split("\n</agents>", 1)[0]
    return [line for line in agents_block.splitlines() if line.startswith("#")]


def test_topk_contains_gold_for_needle(tmp_path):
    from evals.setups.b2_common import B2Common

    prepared = B2Common(k=1, recent=0, embeddings=False).prepare(
        _world(), _scenario(), tmp_path
    )

    assert _card_lines(prepared) == [
        "#2 Tokyo ramen research · waiting on you: Shortlist includes the distinctive word yuzu · last active 2h ago"
    ]


def test_cards_bounded(tmp_path):
    from evals.setups.b2_common import B2Common

    prepared = B2Common(k=2, recent=1, embeddings=False).prepare(
        _world(), _scenario(), tmp_path
    )

    assert len(_card_lines(prepared)) <= 3
    assert len(_card_lines(prepared)) == len(set(_card_lines(prepared)))


def test_message_layout_matches_upstream(tmp_path):
    from evals.harness.transcript import render_history
    from evals.setups.b2_common import B2Common

    history = [
        Turn(
            role="user",
            text="Find dinner in Tokyo",
            ts="2026-11-20T12:00:00Z",
        ),
        Turn(
            role="poke",
            text="I am checking.",
            ts="2026-11-20T12:00:01Z",
        ),
    ]
    scenario = _scenario("Show me the yuzu option", history)
    prepared = B2Common(k=1, recent=0, embeddings=False).prepare(
        _world(), scenario, tmp_path
    )
    expected = (
        f"<conversation_history>\n{render_history(history, _world())}\n</conversation_history>\n\n"
        "<agents>\n"
        "#2 Tokyo ramen research · waiting on you: Shortlist includes the distinctive word yuzu · last active 2h ago\n"
        "</agents>\n\n"
        "<new_user_message>\nShow me the yuzu option\n</new_user_message>"
    )

    assert prepared.messages == [{"role": "user", "content": expected}]
    assert prepared.prompt_chars == len(prepared.system_prompt) + len(expected)


def test_search_tool_returns_cards(tmp_path):
    from evals.setups.b2_common import B2Common

    prepared = B2Common(embeddings=False).prepare(_world(), _scenario(), tmp_path)

    result = prepared.handle_tool("search_agents", {"query": "invoice 402", "limit": 1})

    assert result == {
        "agents": [
            "#3 Invoice follow-up · waiting on you: Waiting for Bob's payment date · last active 3h ago"
        ]
    }


def test_duplicate_guard_triggers_and_create_new_bypasses(tmp_path):
    from evals.setups.b2_common import B2Common

    prepared = B2Common(embeddings=False).prepare(_world(), _scenario(), tmp_path)
    args = {
        "agent_name": "Alice quarterly deck email",
        "instructions": "Draft the Q3 deck email for Alice and await approval",
    }

    guarded = prepared.handle_tool("send_message_to_agent", args)
    bypassed = prepared.handle_tool(
        "send_message_to_agent", {**args, "create_new": True}
    )

    assert guarded["status"] == "possible_duplicate"
    assert guarded["candidates"][0].startswith("#1 Email to Alice")
    assert bypassed == {"status": "submitted", "new_agent_created": True}


def test_hash_id_resolves(tmp_path):
    from evals.setups.b2_common import B2Common

    prepared = B2Common(embeddings=False).prepare(_world(), _scenario(), tmp_path)

    assert prepared.resolve_target("#3") == 3
    assert prepared.resolve_target("#999") is None
    assert prepared.resolve_target("TOKYO RAMEN RESEARCH") == 2
    assert prepared.handle_tool(
        "send_message_to_agent",
        {"agent_name": "#3", "instructions": "Check for a reply"},
    ) == {"status": "submitted", "agent": "#3 Invoice follow-up"}


def test_embedding_cache_used(tmp_path, monkeypatch):
    import evals.setups.b2_common as b2_module
    from evals.setups.b2_common import B2Common

    cache_dir = tmp_path / "embedding-cache"
    monkeypatch.setattr(b2_module, "_EMBEDDING_CACHE_DIR", cache_dir)
    seen: list[str] = []

    def fake_embedder(texts: list[str]) -> list[list[float]]:
        seen.extend(texts)
        return [
            [float(len(text)), float(sum(map(ord, text)) % 101), 1.0]
            for text in texts
        ]

    setup = B2Common(embeddings=True, embedder=fake_embedder)
    world = _world()
    scenario = _scenario()
    setup.prepare(world, scenario, tmp_path)
    first_seen = list(seen)
    setup.prepare(world, scenario, tmp_path)

    assert first_seen
    assert seen == first_seen
    assert Counter(seen).most_common(1)[0][1] == 1
    assert len(list(cache_dir.glob("*.json"))) == len(set(seen))


def test_lexical_b2_is_labelled_apart_from_embedding_b2():
    """Without OPENAI_API_KEY, `--setups b2` silently ran lexical-only under the same
    name, so rows could not say which B2 was measured and the two would merge."""
    from evals.setups.b2_common import B2Common

    assert B2Common(embeddings=True, embedder=lambda texts: [[1.0] for _ in texts]).name == "b2_common"
    assert B2Common(embeddings=False).name == "b2_common-lexical"


def test_b2_cards_carry_state_topic_and_archived_like_b1(tmp_path):
    """A done agent with no note rendered as just '#id name ·  · age': no state, no topic, no
    archived flag, although B1 and Ours show all three. Most needle targets look like that."""
    from evals.setups.b2_common import _format_card

    old = WorldAgent(id=9, name="Japan visa paperwork", topic="Collect documents for the Japan visa",
                     created_at="2026-08-01T09:00:00Z", last_active_at="2026-09-01T09:00:00Z",
                     state="done", state_note="", refs=[], archived=True)
    card = _format_card(old, "2026-11-20T15:00:00Z")
    assert "archived, done: Collect documents for the Japan visa" in card


def test_atomic_json_write_failure_preserves_old_file_and_cleans_temp(tmp_path, monkeypatch):
    import evals.setups.b2_common as b2_module

    target = tmp_path / "vector.json"
    original = b"[0.0,1.0]"
    target.write_bytes(original)

    def partial_dump(payload, handle, **kwargs):
        handle.write("[9.0")
        raise OSError("simulated crash during write")

    monkeypatch.setattr(b2_module.json, "dump", partial_dump)

    with pytest.raises(OSError, match="simulated crash"):
        b2_module._write_json_atomic(target, [9.0, 10.0])

    assert target.read_bytes() == original
    assert [path.name for path in tmp_path.iterdir()] == [target.name]


def test_embedding_cache_write_round_trips_byte_compatibly(tmp_path, monkeypatch):
    import evals.setups.b2_common as b2_module
    from evals.setups.b2_common import B2Common

    cache_dir = tmp_path / "embedding-cache"
    monkeypatch.setattr(b2_module, "_EMBEDDING_CACHE_DIR", cache_dir)
    text = "café schedule — "
    vector = [0.0, -1.5, 1e300, 2.0]
    setup = B2Common(embeddings=True, embedder=lambda texts: [vector for _ in texts])

    assert setup._embeddings_for([text]) == [vector]

    digest = hashlib.sha256(f"{b2_module._EMBEDDING_MODEL}\0{text}".encode("utf-8")).hexdigest()
    cache_file = cache_dir / f"{digest}.json"
    assert cache_file.read_bytes() == json.dumps(vector, separators=(",", ":")).encode("utf-8")

    def fail_if_called(texts):
        raise AssertionError("cache round-trip did not satisfy the second read")

    setup.embedder = fail_if_called
    assert setup._embeddings_for([text]) == [vector]


def test_corrupt_embedding_cache_is_treated_as_a_miss_and_rewritten(tmp_path, monkeypatch):
    import evals.setups.b2_common as b2_module
    from evals.setups.b2_common import B2Common

    cache_dir = tmp_path / "embedding-cache"
    monkeypatch.setattr(b2_module, "_EMBEDDING_CACHE_DIR", cache_dir)
    cache_dir.mkdir()
    text = "corrupt cache input"
    digest = hashlib.sha256(f"{b2_module._EMBEDDING_MODEL}\0{text}".encode("utf-8")).hexdigest()
    cache_file = cache_dir / f"{digest}.json"
    cache_file.write_text("{not json", encoding="utf-8")
    calls = 0

    def fake_embedder(texts: list[str]) -> list[list[float]]:
        nonlocal calls
        calls += 1
        return [[3.0, -0.0] for _ in texts]

    setup = B2Common(embeddings=True, embedder=fake_embedder)

    assert setup._embeddings_for([text]) == [[3.0, -0.0]]
    assert calls == 1
    assert json.loads(cache_file.read_text(encoding="utf-8")) == [3.0, -0.0]


def test_atomic_json_write_retries_replace_permission_error(tmp_path, monkeypatch):
    import evals.setups.b2_common as b2_module

    target = tmp_path / "vector.json"
    target.write_bytes(b"[0.0]")
    real_replace = b2_module.os.replace
    real_fsync = b2_module.os.fsync
    attempts = 0
    sleeps = []
    fsyncs = []

    def flaky_replace(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("reader still has the file open")
        return real_replace(source, destination)

    def spy_fsync(descriptor):
        fsyncs.append(descriptor)
        return real_fsync(descriptor)

    monkeypatch.setattr(b2_module.os, "replace", flaky_replace)
    monkeypatch.setattr(b2_module.os, "fsync", spy_fsync)
    monkeypatch.setattr(b2_module.time, "sleep", lambda seconds: sleeps.append(seconds))

    b2_module._write_json_atomic(target, [1.0])

    assert attempts == 3
    assert len(sleeps) == 2
    assert len(fsyncs) == 1
    assert json.loads(target.read_text(encoding="utf-8")) == [1.0]


def test_atomic_json_write_raises_after_replace_retries_and_cleans_temp(tmp_path, monkeypatch):
    import evals.setups.b2_common as b2_module

    target = tmp_path / "vector.json"
    original = b"[0.0]"
    target.write_bytes(original)
    attempts = 0

    def locked_replace(source, destination):
        nonlocal attempts
        attempts += 1
        raise PermissionError("reader still has the file open")

    monkeypatch.setattr(b2_module.os, "replace", locked_replace)
    monkeypatch.setattr(b2_module.time, "sleep", lambda seconds: None)

    with pytest.raises(PermissionError, match="reader still has the file open"):
        b2_module._write_json_atomic(target, [1.0])

    assert attempts == 5
    assert target.read_bytes() == original
    assert [path.name for path in tmp_path.iterdir()] == [target.name]


def test_atomic_json_write_concurrent_readers_never_see_partial_file(tmp_path):
    import evals.setups.b2_common as b2_module

    target = tmp_path / "vector.json"
    width = 2000
    b2_module._write_json_atomic(target, [0.0] * width)
    errors: list[BaseException] = []
    stop = threading.Event()

    def writer() -> None:
        try:
            for iteration in range(1, 31):
                b2_module._write_json_atomic(target, [float(iteration)] * width)
        except BaseException as exc:  # pragma: no cover - failure is asserted below
            errors.append(exc)
        finally:
            stop.set()

    def reader() -> None:
        while not stop.is_set():
            try:
                value = json.loads(target.read_text(encoding="utf-8"))
                if len(value) != width or len(set(value)) != 1:
                    errors.append(AssertionError("reader saw a partial vector"))
            except PermissionError:
                if os.name != "nt":
                    raise
            except BaseException as exc:  # pragma: no cover - failure is asserted below
                errors.append(exc)
            if os.name == "nt":
                time.sleep(0.001)

    threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert all(not thread.is_alive() for thread in threads)
    assert errors == []
