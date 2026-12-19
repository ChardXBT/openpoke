"""Prompt-cache measurement with provider-shaped fake responses."""

import asyncio
import json
from pathlib import Path

import pytest

from evals.caching.run import main, measure, summarize
from evals.harness.llm import Budget, LLMClient, Pricing, Price
from tests.evals.atomic_write_simulation import install_partial_write_crash, temporary_files


class _Pricing(Pricing):
    def __init__(self):
        self._prices = {"m": Price(1e-6, 2e-6, 100_000)}


def test_fake_cache_measure_reports_hit_and_miss_counts():
    summary, rows = asyncio.run(measure(4))
    assert summary == {
        "requests": 4,
        "cache_hit_requests": 3,
        "cache_miss_requests": 1,
        "cache_hit_rate": 0.75,
        "prompt_tokens": 4800,
        "cached_prompt_tokens": 3600,
        "uncached_prompt_tokens": 1200,
        "cache_creation_tokens": 1200,
    }
    assert len(rows) == 4 and all("message" not in row for row in rows)


def test_cache_measurement_rejects_zero_and_negative_turns():
    with pytest.raises(ValueError):
        asyncio.run(measure(0))
    with pytest.raises(ValueError):
        asyncio.run(measure(-2))


def test_openai_nested_cache_usage_is_parsed(tmp_path):
    async def transport(url, headers, payload):
        return 200, {"choices": [{"message": {"content": "ok"}}], "usage": {
            "prompt_tokens": 100, "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 80}, "cache_creation_tokens": 20,
        }}

    client = LLMClient("m", Budget(1.0, tmp_path / "l.json"), pricing=_Pricing(), transport=transport)
    res = asyncio.run(client.complete("s", [], []))
    assert (res.cached_prompt_tokens, res.cache_creation_tokens) == (80, 20)


def test_anthropic_style_cache_usage_is_parsed(tmp_path):
    async def transport(url, headers, payload):
        return 200, {"choices": [{"message": {"content": "ok"}}], "usage": {
            "input_tokens": 100, "output_tokens": 5,
            "cache_read_input_tokens": 75, "cache_creation_input_tokens": 25,
        }}

    client = LLMClient("m", Budget(1.0, tmp_path / "l.json"), pricing=_Pricing(), transport=transport)
    res = asyncio.run(client.complete("s", [], []))
    assert (res.prompt_tokens, res.completion_tokens, res.cached_prompt_tokens, res.cache_creation_tokens) == (200, 5, 75, 25)


def test_summarize_empty_and_missing_cache_fields():
    assert summarize([])["cache_hit_rate"] == 0.0


def test_malformed_cache_usage_shapes_fall_back_to_zero(tmp_path):
    async def transport(url, headers, payload):
        return 200, {"choices": [{"message": {"content": "ok"}}], "usage": {
            "prompt_tokens": 100, "completion_tokens": 5,
            "prompt_tokens_details": [], "cached_prompt_tokens": "bad", "cache_creation_tokens": None,
        }}

    client = LLMClient("m", Budget(1.0, tmp_path / "l.json"), pricing=_Pricing(), transport=transport)
    res = asyncio.run(client.complete("s", [], []))
    assert (res.cached_prompt_tokens, res.cache_creation_tokens) == (0, 0)


def test_anthropic_prompt_total_includes_cached_and_created_tokens(tmp_path):
    async def transport(url, headers, payload):
        return 200, {"choices": [{"message": {"content": "ok"}}], "usage": {
            "input_tokens": 100, "output_tokens": 5,
            "cache_read_input_tokens": 75, "cache_creation_input_tokens": 25,
        }}

    client = LLMClient("m", Budget(1.0, tmp_path / "l.json"), pricing=_Pricing(), transport=transport)
    res = asyncio.run(client.complete("s", [], []))
    assert res.prompt_tokens == 200


def test_caching_summary_json_round_trips_exact_baseline_bytes(tmp_path):
    assert main(["--out", str(tmp_path)]) == 0

    baseline_path = Path(__file__).resolve().parents[2] / "evals" / "caching" / "baseline" / "summary.json"
    assert (tmp_path / "summary.json").read_bytes() == baseline_path.read_bytes().replace(b"\r\n", b"\n")
    assert temporary_files(tmp_path) == []


def test_caching_summary_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "summary.json"
    original = b'{"old": "summary"}\n'
    target.write_bytes(original)
    install_partial_write_crash(monkeypatch, target)

    with pytest.raises(OSError, match="simulated crash during write"):
        main(["--out", str(tmp_path)])

    assert target.read_bytes() == original
    assert temporary_files(tmp_path) == []


class _CachePricing(Pricing):
    def __init__(self):
        self._prices = {"m": Price(1e-6, 2e-6, 100_000, cache_read=1e-7, cache_write=1.25e-6)}


def _make_client(tmp_path, usage, pricing=None):
    async def transport(url, headers, payload):
        return 200, {"choices": [{"message": {"content": "ok"}}], "usage": usage}

    return LLMClient("m", Budget(1.0, tmp_path / "ledger.json"), pricing=pricing or _CachePricing(), transport=transport)


def test_openai_cached_tokens_are_priced_as_cache_reads(tmp_path):
    client = _make_client(tmp_path, {
        "prompt_tokens": 100, "completion_tokens": 10,
        "prompt_tokens_details": {"cached_tokens": 60},
    })
    res = asyncio.run(client.complete("s", [], []))
    assert res.prompt_tokens == 100
    assert res.cached_prompt_tokens == 60
    assert res.cache_creation_tokens == 0
    assert res.uncached_prompt_tokens == 40
    assert res.cost_usd == pytest.approx(40 * 1e-6 + 60 * 1e-7 + 10 * 2e-6)
    assert res.cache_cost_unknown is False


def test_anthropic_cache_read_and_creation_are_separate(tmp_path):
    client = _make_client(tmp_path, {
        "prompt_tokens": 120, "completion_tokens": 10,
        "cache_read_input_tokens": 50, "cache_creation_input_tokens": 30,
    })
    res = asyncio.run(client.complete("s", [], []))
    assert res.uncached_prompt_tokens == 40
    assert res.cached_prompt_tokens == 50
    assert res.cache_creation_tokens == 30
    assert res.cost_usd == pytest.approx(40 * 1e-6 + 50 * 1e-7 + 30 * 1.25e-6 + 10 * 2e-6)


def test_unknown_cache_price_is_conservative_and_explicit(tmp_path):
    client = _make_client(tmp_path, {
        "prompt_tokens": 100, "completion_tokens": 0,
        "prompt_tokens_details": {"cached_tokens": 90},
    }, _Pricing())
    res = asyncio.run(client.complete("s", [], []))
    assert res.cost_usd == pytest.approx(100 * 1e-6)
    assert res.cache_cost_unknown is True


def test_pricing_reads_and_validates_openrouter_cache_price_fields(tmp_path):
    models = tmp_path / "models.json"
    models.write_text('{"data":[{"id":"m","context_length":1000,"pricing":{"prompt":"0.000001","completion":"0.000002","input_cache_read":"0.0000001","input_cache_write":"0.00000125"}},{"id":"bad","context_length":1000,"pricing":{"prompt":"0.000001","completion":"0.000002","input_cache_read":"-1","input_cache_write":"NaN"}}]}', encoding="utf-8")
    pricing = Pricing(models)
    price = pricing.get("m")
    assert price.cache_read == pytest.approx(1e-7)
    assert price.cache_write == pytest.approx(1.25e-6)
    bad = pricing.get("bad")
    assert bad.cache_read is None
    assert bad.cache_write is None


def test_inconsistent_cache_totals_are_priced_uncached_and_flagged(tmp_path):
    client = _make_client(tmp_path, {
        "prompt_tokens": 10, "completion_tokens": 0,
        "prompt_tokens_details": {"cached_tokens": 9}, "cache_creation_input_tokens": 8,
    })
    res = asyncio.run(client.complete("s", [], []))
    assert res.uncached_prompt_tokens == 10
    assert res.cached_prompt_tokens == 0 and res.cache_creation_tokens == 0
    assert res.cost_usd == pytest.approx(10 * 1e-6)
    assert res.cache_cost_unknown is True


def test_negative_token_counts_never_undercharge(tmp_path):
    client = _make_client(tmp_path, {
        "prompt_tokens": -100,
        "completion_tokens": -10,
    })
    res = asyncio.run(client.complete("s", [], []))
    assert res.prompt_tokens == 0
    assert res.completion_tokens == 0
    assert res.cost_usd == 0


def test_negative_reported_cost_falls_back_to_conservative_pricing(tmp_path):
    client = _make_client(tmp_path, {
        "prompt_tokens": 100,
        "completion_tokens": 10,
        "cost": -0.5,
    })
    res = asyncio.run(client.complete("s", [], []))
    assert res.cost_usd == pytest.approx(100 * 1e-6 + 10 * 2e-6)


def test_nonfinite_cache_counts_are_conservative(tmp_path):
    client = _make_client(tmp_path, {
        "prompt_tokens": 10,
        "completion_tokens": 0,
        "prompt_tokens_details": {"cached_tokens": float("inf")},
    })
    res = asyncio.run(client.complete("s", [], []))
    assert res.uncached_prompt_tokens == 10
    assert res.cached_prompt_tokens == 0
    assert res.cost_usd == pytest.approx(10 * 1e-6)
