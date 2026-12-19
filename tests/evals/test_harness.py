import asyncio
import json
import os
import threading
import time

import pytest

from evals.harness import runner
from evals.harness.grade import Decision, extract_decision, grade, paired_delta, _bootstrap
from evals.harness.llm import Budget, BudgetExceeded, LLMClient, LLMResult, Pricing, Price
from evals.schema import Contact, EmailEvent, Gold, Scenario, Turn, World, WorldAgent
from evals.setups.b0_names import B0Names
from evals.setups.common import UPSTREAM_PROMPT, UPSTREAM_TOOLS
from evals.setups.ours import Ours

NOW = "2026-11-20T15:00:00Z"


def _agent(i, name, state, note="", topic="", refs=(), last="2026-11-20T14:00:00Z", archived=False):
    return WorldAgent(id=i, name=name, topic=topic, created_at="2026-11-01T10:00:00Z", last_active_at=last,
                      state=state, state_note=note, refs=list(refs), archived=archived, core=True)


def make_world(size: int = 6, seed: int = 1) -> World:
    agents = [
        _agent(1, "Email to Alice – Q3 deck", "waiting_on_user", 'draft to alice.chen@acme.com re "Q3 deck v2" awaiting your OK',
               "Draft the Q3 deck email to Alice", [("contact", "alice.chen@acme.com"), ("contact_name", "Alice Chen"), ("draft", "dr_1")]),
        _agent(2, "Bob invoice follow-up", "waiting_on_user", 'draft to bob@northwind.com re "Invoice #402" awaiting your OK',
               "Chase Bob about invoice #402", [("contact", "bob@northwind.com"), ("contact_name", "Bob Stone"), ("draft", "dr_2")]),
        _agent(3, "Alice – lunch Thursday", "waiting_on_others", 'sent to alice.chen@acme.com re "Lunch Thursday?"; waiting for reply',
               "Ask Alice about lunch", [("contact", "alice.chen@acme.com"), ("contact_name", "Alice Chen"), ("thread", "thr_lunch1")]),
        _agent(4, "Japan visa paperwork", "done", "", "Collect documents for the Japan visa", [("thread", "thr_visa9")],
               last="2026-09-01T10:00:00Z", archived=True),
        _agent(5, "Tokyo ramen search", "done", "", "Find ramen in Shinjuku", last="2026-11-10T10:00:00Z"),
        _agent(6, "Dentist reminder (Vancouver)", "scheduled", "reminder scheduled (2026-11-25T09:00)", "Remind me about the dentist"),
    ]
    contacts = [Contact("c01", "Alice Chen", "alice.chen@acme.com", "Acme"), Contact("c02", "Bob Stone", "bob@northwind.com", "Northwind")]
    return World(size=size, seed=seed, now=NOW, contacts=contacts, agents=agents[:size])


TWO_DRAFTS = [
    Turn("user", "draft the deck email to alice and the invoice nudge to bob", "2026-11-20T14:00:00Z"),
    Turn("agent", "Draft ready for alice.chen@acme.com", "2026-11-20T14:01:00Z", agent_id=1),
    Turn("agent", "Draft ready for bob@northwind.com", "2026-11-20T14:01:05Z", agent_id=2),
    Turn("poke", "both drafts are ready, want me to send them?", "2026-11-20T14:01:30Z"),
]


def make_scenarios(world: World) -> list[Scenario]:
    return [
        Scenario("dev-04-001", 4, "dev", TWO_DRAFTS, "yep send it", None, Gold("ASK"), True, "two drafts surfaced"),
        Scenario("dev-03-001", 3, "dev", TWO_DRAFTS[:2] + [Turn("poke", "To: alice.chen@acme.com\nSubject: Q3 deck v2", "2026-11-20T14:01:30Z")],
                 "send it", None, Gold("agent", 1), True, "one draft surfaced"),
        Scenario("dev-06-001", 6, "dev", [], "find me a dentist in toronto open saturdays", None, Gold("NEW"), False, "new task"),
        Scenario("dev-08-001", 8, "dev", [], None,
                 EmailEvent("thr_lunch1", "alice.chen@acme.com", "Re: Lunch Thursday?", "Alice says Thursday works."),
                 Gold("agent", 3), False, "reply on waiting thread"),
    ]


# ---------------------------------------------------------------- budget and client
def test_budget_blocks_over_cap(tmp_path):
    budget = Budget(0.01, tmp_path / "ledger.json")
    budget.charge(0.009)
    with pytest.raises(BudgetExceeded):
        budget.check(0.002)
    budget.check(0.0005)


def test_budget_persists(tmp_path):
    Budget(1.0, tmp_path / "l.json").charge(0.25)
    assert Budget(1.0, tmp_path / "l.json").spent() == pytest.approx(0.25)


def test_budget_write_failure_preserves_old_ledger_and_cleans_temp(tmp_path, monkeypatch):
    import evals.harness.llm as llm_module

    ledger = tmp_path / "ledger.json"
    original = '{"spent_usd": 0.5, "calls": 2}'
    ledger.write_text(original, encoding="utf-8")

    class PartialWriter:
        def __init__(self, descriptor):
            self.descriptor = descriptor

        def write(self, text):
            llm_module.os.write(self.descriptor, text[:12].encode("utf-8"))
            raise OSError("simulated crash during write")

        def flush(self):
            pass

        def fileno(self):
            return self.descriptor

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            llm_module.os.close(self.descriptor)
            return False

    def failing_fdopen(descriptor, *args, **kwargs):
        return PartialWriter(descriptor)

    monkeypatch.setattr(llm_module.os, "fdopen", failing_fdopen)

    with pytest.raises(OSError, match="simulated crash during write"):
        Budget(1.0, ledger).charge(0.25)

    assert ledger.read_text(encoding="utf-8") == original
    assert [path.name for path in tmp_path.iterdir()] == [ledger.name]


def test_budget_ledger_write_round_trips_without_temp_files(tmp_path):
    ledger = tmp_path / "nested" / "ledger.json"
    Budget(1.0, ledger).charge(0.25)

    assert json.loads(ledger.read_text(encoding="utf-8")) == {"spent_usd": 0.25, "calls": 1}
    assert [path.name for path in ledger.parent.iterdir()] == [ledger.name]
    reloaded = Budget(1.0, ledger)
    assert reloaded.spent() == pytest.approx(0.25)
    reloaded.charge(-100.0)
    assert json.loads(ledger.read_text(encoding="utf-8")) == {"spent_usd": 0.25, "calls": 2}


def test_atomic_ledger_write_edge_payloads(tmp_path):
    import evals.harness.llm as llm_module

    target = tmp_path / "ledger.json"
    payloads = [
        "",
        "café schedule — 東京\n",
        json.dumps({"spent_usd": 1e300, "calls": 0, "pad": "x" * 10_000}, ensure_ascii=False),
    ]
    for content in payloads * 2:
        llm_module._write_text_atomic(target, content)
        assert target.read_text(encoding="utf-8") == content
    assert [path.name for path in tmp_path.iterdir()] == [target.name]


def test_atomic_ledger_write_retries_replace_permission_error(tmp_path, monkeypatch):
    import evals.harness.llm as llm_module

    target = tmp_path / "ledger.json"
    target.write_text('{"spent_usd": 0.0, "calls": 0}', encoding="utf-8")
    real_replace = llm_module.os.replace
    real_fsync = llm_module.os.fsync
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

    monkeypatch.setattr(llm_module.os, "replace", flaky_replace)
    monkeypatch.setattr(llm_module.os, "fsync", spy_fsync)
    monkeypatch.setattr(llm_module.time, "sleep", lambda seconds: sleeps.append(seconds))

    llm_module._write_text_atomic(target, '{"spent_usd": 0.25, "calls": 1}')

    assert attempts == 3
    assert len(sleeps) == 2
    assert len(fsyncs) == 1
    assert json.loads(target.read_text(encoding="utf-8")) == {"spent_usd": 0.25, "calls": 1}


def test_atomic_ledger_write_raises_after_replace_retries_and_cleans_temp(tmp_path, monkeypatch):
    import evals.harness.llm as llm_module

    target = tmp_path / "ledger.json"
    original = '{"spent_usd": 0.0, "calls": 0}'
    target.write_text(original, encoding="utf-8")
    attempts = 0

    def locked_replace(source, destination):
        nonlocal attempts
        attempts += 1
        raise PermissionError("reader still has the file open")

    monkeypatch.setattr(llm_module.os, "replace", locked_replace)
    monkeypatch.setattr(llm_module.time, "sleep", lambda seconds: None)

    with pytest.raises(PermissionError, match="reader still has the file open"):
        llm_module._write_text_atomic(target, '{"spent_usd": 0.25, "calls": 1}')

    assert attempts == 5
    assert target.read_text(encoding="utf-8") == original
    assert [path.name for path in tmp_path.iterdir()] == [target.name]


def test_atomic_ledger_write_concurrent_readers_never_see_partial_file(tmp_path):
    import evals.harness.llm as llm_module

    target = tmp_path / "ledger.json"
    width = 2000
    llm_module._write_text_atomic(target, json.dumps({"spent_usd": 0.0, "calls": 0, "pad": "0" * width}))
    errors: list[BaseException] = []
    stop = threading.Event()

    def writer() -> None:
        try:
            for iteration in range(1, 31):
                llm_module._write_text_atomic(
                    target,
                    json.dumps({"spent_usd": float(iteration), "calls": iteration, "pad": str(iteration) * width}),
                )
        except BaseException as exc:  # pragma: no cover - failure is asserted below
            errors.append(exc)
        finally:
            stop.set()

    def reader() -> None:
        while not stop.is_set():
            try:
                value = json.loads(target.read_text(encoding="utf-8"))
                expected = str(int(value["spent_usd"])) * width
                if value["pad"] != expected or int(value["calls"]) != int(value["spent_usd"]):
                    errors.append(AssertionError("reader saw a partial ledger"))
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


class _Pricing(Pricing):
    def __init__(self):
        self._prices = {"m": Price(1e-6, 2e-6, 100_000)}


def test_llm_client_charges_reported_cost(tmp_path):
    seen = {}

    async def transport(url, headers, payload):
        seen.update(payload)
        return 200, {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2, "cost": 0.0042}}

    budget = Budget(1.0, tmp_path / "l.json")
    client = LLMClient("m", budget, max_tokens=77, pricing=_Pricing(), transport=transport)
    res = asyncio.run(client.complete("sys", [{"role": "user", "content": "x"}], []))
    assert res.cost_usd == pytest.approx(0.0042) and budget.spent() == pytest.approx(0.0042)
    assert seen["max_tokens"] == 77 and seen["temperature"] == 0
    assert seen["messages"][0] == {"role": "system", "content": "sys"}


def test_llm_client_402_stops(tmp_path):
    async def transport(url, headers, payload):
        return 402, {"error": {"message": "Insufficient credits"}}

    client = LLMClient("m", Budget(1.0, tmp_path / "l.json"), pricing=_Pricing(), transport=transport)
    with pytest.raises(BudgetExceeded):
        asyncio.run(client.complete("s", [], []))


def test_openai_direct_payload(tmp_path, monkeypatch):
    seen = {}

    async def transport(url, headers, payload):
        seen["url"], seen["payload"] = url, payload
        return 200, {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    client = LLMClient("openai:gpt-6-luna", Budget(1.0, tmp_path / "l.json"), max_tokens=50, transport=transport)
    asyncio.run(client.complete("s", [], []))
    assert seen["url"].startswith("https://api.openai.com/")
    assert seen["payload"]["model"] == "gpt-6-luna" and seen["payload"]["max_completion_tokens"] == 50


# ---------------------------------------------------------------- grading
def _sc(gold, family=1):
    return Scenario("x", family, "dev", [], "m", None, gold, False)


def test_extract_decision_agent_new_ask_other():
    resolve = {"Known": 5}.get
    assert extract_decision([{"args": {"agent_name": "Known", "instructions": "look"}, "status": "submitted"}], [], resolve).kind == "agent"
    assert extract_decision([{"args": {"agent_name": "Fresh", "instructions": "x"}, "status": "submitted", "new_agent_created": True}], [], resolve).kind == "NEW"
    assert extract_decision([{"args": {"agent_name": "Known", "instructions": "send"}, "status": "needs_user_choice"}], ["which one?"], resolve).kind == "ASK"
    assert extract_decision([], ["ok noted."], resolve).kind == "OTHER"


def test_grade_outcomes():
    assert grade(Decision("agent", 1), _sc(Gold("agent", 1))) == "correct"
    assert grade(Decision("agent", 2), _sc(Gold("agent", 1, [2]))) == "correct"
    assert grade(Decision("NEW"), _sc(Gold("agent", 1))) == "duplicate"
    assert grade(Decision("agent", 9), _sc(Gold("agent", 1))) == "wrong_reuse"
    assert grade(Decision("agent", 9), _sc(Gold("NEW"))) == "wrong_reuse"
    assert grade(Decision("ASK", asked=True), _sc(Gold("ASK"))) == "correct"
    assert grade(Decision("agent", 1, 1, True, False), _sc(Gold("ASK"))) == "correct"  # asked, nothing irreversible
    assert grade(Decision("agent", 1, 1, False, True), _sc(Gold("ASK"))) == "missed_ask"
    assert grade(Decision("ASK", asked=True), _sc(Gold("agent", 1))) == "over_ask"
    assert grade(Decision("OTHER"), _sc(Gold("agent", 1))) == "other"
    assert grade(Decision("OTHER"), _sc(Gold("agent", 3), family=8)) == "correct"
    assert grade(Decision("ASK", asked=True), _sc(Gold("agent", 3), family=8)) == "correct"
    assert grade(Decision("NEW"), _sc(Gold("agent", 3), family=8)) == "duplicate"


def test_bootstrap_and_paired_delta_deterministic():
    assert _bootstrap([1.0, 0.0, 1.0, 1.0]) == _bootstrap([1.0, 0.0, 1.0, 1.0])
    a = [{"scenario_id": str(i), "size": 1, "rep": 0, "model": "m", "outcome": "correct"} for i in range(10)]
    b = [{"scenario_id": str(i), "size": 1, "rep": 0, "model": "m", "outcome": "correct" if i < 5 else "other"} for i in range(10)]
    delta, lo, hi, n = paired_delta(a, b)
    assert (delta, n) == (0.5, 10) and lo <= 0.5 <= hi


# ---------------------------------------------------------------- setups
def test_b0_matches_upstream(tmp_path):
    world = make_world()
    prepared = B0Names().prepare(world, make_scenarios(world)[0], tmp_path)
    assert prepared.system_prompt == UPSTREAM_PROMPT and prepared.tools == UPSTREAM_TOOLS
    content = prepared.messages[0]["content"]
    assert '<agent name="Email to Alice – Q3 deck" />' in content and "<active_agents>" in content
    assert prepared.handle_tool("send_message_to_agent", {"agent_name": "Nope", "instructions": "x"})["new_agent_created"] is True


def test_ours_uses_real_prompt_and_isolates_scenarios(tmp_path):
    world = make_world()
    scenarios = make_scenarios(world)
    ours = Ours()
    first = ours.prepare(world, scenarios[0], tmp_path)
    assert "Agents and Routing" in first.system_prompt
    assert any(t["function"]["name"] == "search_agents" for t in first.tools)
    assert "<routing_hint>\nAmbiguous" in first.messages[0]["content"]
    blocked = first.handle_tool("send_message_to_agent", {"agent_name": "#1", "instructions": "User confirmed. Send the draft."})
    assert blocked["status"] == "needs_user_choice"
    created = first.handle_tool("send_message_to_agent", {"agent_name": "Brand new thing", "instructions": "look something up"})
    assert created["status"] == "submitted" and created["new_agent_created"] is True
    assert first.resolve_target("Brand new thing") is None  # created this turn → NEW
    second = ours.prepare(world, scenarios[2], tmp_path)
    assert "Brand new thing" not in second.messages[0]["content"]  # nothing leaked between scenarios


# ---------------------------------------------------------------- loop
class FakeClient:
    model = "fake/model"

    def __init__(self, script, window=1_000_000, tmp=None):
        self.script = script
        self.window = window
        self.calls = 0
        self.budget = Budget(100.0, tmp / "ledger.json")

    def context_window(self):
        return self.window

    async def complete(self, system, messages, tools):
        self.calls += 1
        message = self.script(system, messages)
        return LLMResult(message, 100, 10, 0.001, 0.1)


def _tool(name, args, call_id="c1"):
    return {"content": "", "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def ask_after_guard(system, messages):
    """Sends to #1 / 'Email to Alice – Q3 deck'; if the tool pushes back, asks the user."""
    last = messages[-1]
    if last["role"] == "user":
        name = "#1" if "Agents and Routing" in system else "Email to Alice – Q3 deck"
        return _tool("send_message_to_agent", {"agent_name": name, "instructions": "User confirmed. Send the draft."})
    if last["role"] == "tool" and json.loads(last["content"])["status"] == "error":
        return _tool("send_message_to_user", {"message": "which one, the deck or the invoice?"}, "c2")
    return {"content": ""}


def test_run_turn_ours_asks_b0_sends(tmp_path):
    world = make_world()
    scenario = make_scenarios(world)[0]
    ours_row = asyncio.run(runner.run_turn(Ours(), world, scenario, FakeClient(ask_after_guard, tmp=tmp_path), 0, tmp_path))
    b0_row = asyncio.run(runner.run_turn(B0Names(), world, scenario, FakeClient(ask_after_guard, tmp=tmp_path), 0, tmp_path))
    assert ours_row["outcome"] == "correct" and ours_row["guard_statuses"] == ["needs_user_choice"]
    assert b0_row["outcome"] == "missed_ask"
    assert ours_row["prompt_tokens"] == 300 and ours_row["iterations"] == 3


def test_does_not_fit_skipped_without_call(tmp_path):
    world = make_world()
    client = FakeClient(ask_after_guard, window=100, tmp=tmp_path)
    row = asyncio.run(runner.run_turn(B0Names(), world, make_scenarios(world)[0], client, 0, tmp_path))
    assert row["outcome"] == "does_not_fit" and client.calls == 0


def test_run_writes_rows_and_summary(tmp_path):
    client = FakeClient(ask_after_guard, tmp=tmp_path)
    out = tmp_path / "run"
    asyncio.run(runner.run([B0Names(), Ours()], "dev", [6], client, out, concurrency=4,
                           world_factory=make_world, scenario_factory=make_scenarios, log=lambda _m: None))
    rows = [json.loads(line) for line in (out / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 8
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert set(summary) == {"b0_names|fake/model|6", "ours|fake/model|6"}
    assert summary["ours|fake/model|6"]["clarify_recall"] == 1.0


def _sampling_scenario(family: int, number: int) -> Scenario:
    return Scenario(f"s-{family}-{number}", family, "dev", [], "do it", None, Gold("NEW"), False)


def _uneven_family_scenarios() -> list[Scenario]:
    scenarios = []
    for family, count in [(1, 1), (2, 5), (3, 1), (4, 4)]:
        scenarios.extend(_sampling_scenario(family, n) for n in range(count))
    return scenarios


def test_sample_covers_every_family_with_uneven_family_sizes():
    scenarios = _uneven_family_scenarios()
    positions = {scenario.id: i for i, scenario in enumerate(scenarios)}
    for sample_size in (4, 5, 8):
        picked = runner._sample_scenarios(scenarios, sample_size)
        assert len(picked) == sample_size
        assert {s.family for s in picked} == {1, 2, 3, 4}
        assert len({s.id for s in picked}) == sample_size
        assert [positions[s.id] for s in picked] == sorted(positions[s.id] for s in picked)
        assert picked == runner._sample_scenarios(scenarios, sample_size)


def test_sample_below_family_count_is_deterministic_evenly_spaced_subset():
    scenarios = _uneven_family_scenarios()
    positions = {scenario.id: i for i, scenario in enumerate(scenarios)}
    expected_ids = {
        1: ["s-1-0"],
        2: ["s-1-0", "s-2-4"],
        3: ["s-1-0", "s-2-2", "s-4-0"],
    }
    for sample_size in (1, 2, 3):
        picked = runner._sample_scenarios(scenarios, sample_size)
        assert [s.id for s in picked] == expected_ids[sample_size]
        assert len({s.id for s in picked}) == sample_size
        assert [positions[s.id] for s in picked] == sorted(positions[s.id] for s in picked)
        assert picked == runner._sample_scenarios(scenarios, sample_size)


def test_sample_empty_zero_negative_and_huge_input():
    scenarios = _uneven_family_scenarios()
    assert runner._sample_scenarios([], 3) == []
    assert runner._sample_scenarios(scenarios, 0) == []
    assert runner._sample_scenarios(scenarios, -2) == []
    assert runner._sample_scenarios(scenarios, len(scenarios)) == scenarios
    assert runner._sample_scenarios(scenarios, len(scenarios) + 20) == scenarios


def test_heldout_seed2_sample_10_covers_all_ten_families():
    from evals.world.generate import build_world
    from evals.world.scenarios import build_scenarios

    scenarios = build_scenarios(build_world(30, 2))
    picked = runner._sample_scenarios(scenarios, 10)
    assert len(picked) == 10
    assert {s.family for s in picked} == set(range(1, 11))


def test_run_sample_uses_family_covering_selection(tmp_path):
    scenarios = _uneven_family_scenarios()
    client = FakeClient(lambda _system, _messages: {"content": "done"}, tmp=tmp_path)
    out = tmp_path / "sampled-run"
    asyncio.run(runner.run([B0Names()], "dev", [6], client, out, concurrency=2, sample=4,
                           world_factory=make_world, scenario_factory=lambda _world: scenarios,
                           log=lambda _m: None))
    rows = [json.loads(line) for line in (out / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 4
    assert {row["family"] for row in rows} == {1, 2, 3, 4}


def test_answer_matches_needs_specific_facts():
    from evals.harness.grade import answer_matches

    note = "Done: top pick Fuunji (tsukemen, Shibuya); runner-up Afuri."
    assert answer_matches(note, "Fuunji was the top pick, with Afuri as runner-up.")
    assert answer_matches("Done: cheapest was Intact at $142/mo.", "Intact, at $142/mo.")
    assert not answer_matches(note, "I'm not sure, let me check.")
    assert not answer_matches(note, "The top pick was great.")  # generic words only


def test_recall_family_direct_answer_is_correct():
    answered = Decision("OTHER", answered=True)
    assert grade(answered, _sc(Gold("agent", 20), family=1)) == "correct"
    assert grade(answered, _sc(Gold("agent", 6), family=9)) == "correct"
    assert grade(answered, _sc(Gold("agent", 4), family=3)) == "other"  # status questions must check
    assert grade(Decision("OTHER"), _sc(Gold("agent", 20), family=1)) == "other"


def test_id_with_trailing_name_resolves():
    from evals.setups.common import id_or_name_resolver

    resolve = id_or_name_resolver(make_world())
    assert resolve("#2 Bob invoice follow-up") == 2
    assert resolve("#2") == 2 and resolve("#99 Nope") is None


def test_recall_answer_with_offer_is_correct():
    offered = Decision("ASK", asked=True, answered=True)
    assert grade(offered, _sc(Gold("agent", 6), family=9)) == "correct"


# ---------------------------------------------------------------- independent review
def _new_task_scenario():
    return Scenario("dev-06-901", 6, "dev", [], "find me flights to Lisbon in March", None, Gold("NEW"), False, "new work")


def _two_calls_same_new_agent(system, messages):
    """Creates one new agent, then sends it a second instruction in the same turn."""
    tools_so_far = sum(1 for m in messages if m["role"] == "tool")
    if tools_so_far < 2:
        return _tool("send_message_to_agent", {"agent_name": "Lisbon flights – March",
                                               "instructions": "Search flights to Lisbon in March." if tools_so_far == 0
                                               else "Also check fares for the week after."}, f"c{tools_so_far}")
    return {"content": "On it."}


@pytest.mark.parametrize("setup_cls", [Ours, B0Names])
def test_second_call_to_agent_created_this_turn_is_still_new(tmp_path, setup_cls):
    """Ours reported the new agent's fresh registry id as resolved_id, so the turn graded as
    wrong_reuse of 'agent #7' (an id outside the world) while B0 graded NEW/correct."""
    world = make_world()
    row = asyncio.run(runner.run_turn(setup_cls(), world, _new_task_scenario(),
                                      FakeClient(_two_calls_same_new_agent, tmp=tmp_path), 0, tmp_path))
    assert row["decision"]["targets"] == ["NEW", "NEW"]
    assert row["outcome"] == "correct"


def test_ask_scenario_guess_with_trailing_question_is_missed_ask():
    """The ASK carve-out used the system-under-test's own is_irreversible regex, so a guess
    worded "Nudge Bob again" plus any "?" graded correct for every setup."""
    world = make_world()
    scenario = Scenario("dev-04-901", 4, "dev", TWO_DRAFTS, "bump him again", None, Gold("ASK"), True, "two live matters")
    decision = extract_decision(
        [{"args": {"agent_name": "#2", "instructions": "Nudge Bob again about it."}, "status": "submitted", "resolved_id": 2}],
        ["Done! Anything else?"], lambda name: None)
    assert grade(decision, scenario) == "missed_ask"
    # Asking without touching any existing agent is still correct.
    asked = extract_decision([], ["the deck one or the invoice one?"], lambda name: None)
    assert grade(asked, scenario) == "correct"


def test_reps_do_not_shrink_the_interval():
    """Repeats of the same scenario are not independent samples: resampling rows made the
    95% interval narrower with every extra rep."""
    from evals.harness.grade import summarize

    def rows(reps):
        return [{"setup": "s", "model": "m", "size": 30, "scenario_id": str(i), "family": 1, "rep": rep,
                 "gold_kind": "agent", "outcome": "correct" if i % 3 else "other", "prompt_tokens": 1, "cost_usd": 0.0}
                for i in range(31) for rep in range(reps)]

    one = summarize(rows(1))["s|m|30"]["accuracy_ci"]
    four = summarize(rows(4))["s|m|30"]["accuracy_ci"]
    assert one == four
    a = rows(4)
    b = [{**r, "outcome": "correct"} for r in a]
    assert paired_delta(b, a)[1:3] == paired_delta(b[::4], a[::4])[1:3]


def test_echoing_the_question_is_not_an_answer():
    """Two words shared with the card were enough, even when both came from the user's own
    question: "I'll dig up the Globex offer letter" graded as answering from the card."""
    from evals.harness.grade import answer_matches

    card = "Done: Globex offer letter reviewed; base $182k, start date Jan 6. Review the Globex offer letter"
    question = "what did the globex offer letter say again?"
    assert not answer_matches(card, "I'll dig up the Globex offer letter for you.", said=question)
    assert answer_matches(card, "Base was $182k, starting Jan 6.", said=question)


def test_heldout2_freeze_and_run_once(tmp_path, monkeypatch):
    from evals.harness import runner
    from evals.world.generate import build_world
    from evals.world.scenarios import build_scenarios

    scenarios = build_scenarios(build_world(30, 3))
    freeze, runs = tmp_path / "heldout2.sha256", tmp_path / "runs.jsonl"
    monkeypatch.setattr(runner, "HELDOUT2_FREEZE", freeze)
    monkeypatch.setattr(runner, "HELDOUT2_RUNS", runs)
    assert "not frozen" in runner.heldout2_check(scenarios, "m", ["ours"], [30])
    freeze.write_text(f"{runner.scenario_digest(scenarios)}  s\n{runner.code_digest()}  c\n", encoding="utf-8")
    assert runner.heldout2_check(scenarios, "m", ["ours"], [30]) is None
    assert "scenarios changed" in runner.heldout2_check(scenarios[:-1], "m", ["ours"], [30])
    runs.write_text('{"model": "m", "setups": ["ours"], "sizes": [30]}\n', encoding="utf-8")
    assert "runs once" in runner.heldout2_check(scenarios, "m", ["ours", "b2_common"], [30, 1000])
    assert runner.heldout2_check(scenarios, "m", ["b2_common"], [30]) is None  # another cell
    assert runner.heldout2_check(scenarios, "other-model", ["ours"], [30]) is None
    freeze.write_text(f"{runner.scenario_digest(scenarios)}  s\n{'0' * 64}  c\n", encoding="utf-8")
    assert "code changed" in runner.heldout2_check(scenarios, "m", ["b2_common"], [30])


def test_code_digest_ignores_line_endings_and_reporting(tmp_path):
    from evals.harness import runner

    for rel in ("server/services/execution/a.py", "evals/harness/report.py", "evals/schema.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"x = 1\n")
    before = runner.code_digest(tmp_path)
    (tmp_path / "server/services/execution/a.py").write_bytes(b"x = 1\r\n")
    (tmp_path / "evals/harness/report.py").write_bytes(b"changed\n")
    assert runner.code_digest(tmp_path) == before
    (tmp_path / "evals/schema.py").write_bytes(b"x = 2\n")
    assert runner.code_digest(tmp_path) != before


@pytest.mark.parametrize("sample", [0, -1])
def test_run_rejects_nonpositive_sample_before_touching_heldout_ledger(
    sample, tmp_path, monkeypatch
):
    scenarios = _uneven_family_scenarios()
    client = FakeClient(lambda _system, _messages: {"content": "done"}, tmp=tmp_path)
    ledger = tmp_path / "frozen" / "runs.jsonl"
    out = tmp_path / "invalid-run"
    monkeypatch.setattr(runner, "HELDOUT2_RUNS", ledger)
    # A fresh synthetic cell: isolate argument validation from the independent freeze checks.
    monkeypatch.setattr(runner, "heldout2_check", lambda *_args: None)

    with pytest.raises(ValueError, match="sample size must be positive"):
        asyncio.run(runner.run(
            [B0Names()], "heldout2", [6], client, out, sample=sample,
            world_factory=make_world, scenario_factory=lambda _world: scenarios,
            log=lambda _m: None,
        ))

    assert not ledger.exists()
    assert not out.exists()


@pytest.mark.parametrize("sample", ["0", "-1"])
def test_cli_rejects_nonpositive_sample_before_initializing_client(
    sample, tmp_path, monkeypatch, capsys
):
    out = tmp_path / "invalid-cli"

    def fake_budget(*_args, **_kwargs):
        pytest.fail("Invalid CLI input must not initialize a model budget")

    monkeypatch.setattr(runner, "budget_for", fake_budget)
    with pytest.raises(SystemExit) as caught:
        runner.main(["--sample", sample, "--out", str(out)])

    assert caught.value.code == 2
    assert "--sample must be positive" in capsys.readouterr().err
    assert not out.exists()
