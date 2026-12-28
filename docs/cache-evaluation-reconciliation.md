# Cache evaluation reconciliation

Offline documentation only. No model calls, live requests, real usage data, secrets, or settings are used. Every number below is derived by hand-tracing the synthetic harness in `evals/caching/run.py` and the client in `evals/harness/llm.py`, then checked against the checked-in tests in `tests/evals/test_caching.py` and `tests/evals/test_caching_rows_atomic_write.py`.

Default branch checked at `0656c15b3a3ff8575949ed507bf32a13ac661be1`.

## Scope and sources

| Path | Role |
|---|---|
| `evals/caching/run.py` | `FakeCacheTransport`, `measure`, `summarize`, `main` |
| `evals/harness/llm.py` | `LLMClient.complete`, `LLMResult`, `_nonnegative_int`, `_valid_reported_cost`, `Pricing`/`Price` |
| `tests/evals/test_caching.py` | assertions on `measure(4)`, invalid turns, usage parsing, pricing, atomic writes |
| `tests/evals/test_caching_rows_atomic_write.py` | exact-byte `rows.json` baseline and mid-write crash regression |
| `evals/caching/baseline/summary.json` | checked-in canonical 4-turn summary (content inferred from the test assertion; the file itself was not in the supplied excerpt — see Gap 4) |

## How `FakeCacheTransport` decides a hit

`FakeCacheTransport` (`evals/caching/run.py`) is constructed with `prompt_tokens=1200` and `completion_tokens=20`. It keeps `seen_prefixes: set[str]` and a `calls` counter.

On each `__call__(url, headers, payload)`:

1. `calls += 1`.
2. `messages = payload.get("messages")` — this is the full message list assembled by `LLMClient._request`, i.e. `[{system}, *messages_from_measure]`.
3. `stable = messages[:-1]` when the last message has `role == "user"`, otherwise `stable = messages`.
4. `digest = sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()`.
5. `hit = digest in self.seen_prefixes`; then `self.seen_prefixes.add(digest)`.
6. `cached = 1200 if hit else 0`.
7. Returns `200` with `usage = {prompt_tokens: 1200, completion_tokens: 20, prompt_tokens_details: {cached_tokens: cached}, cache_creation_tokens: 0 if hit else 1200, cost: 0}`.

In `measure(turns)`, each turn sends:

```python
messages = [
    {"role": "assistant", "content": STABLE_WORKING_SET},
    {"role": "user", "content": f"turn {turn}: what changed?"},
]
```

`LLMClient._request` prepends `STABLE_SYSTEM`, so the transport receives `[system, assistant, user]`. The last message is `user`, so `stable = [system, assistant]`. The user text varies per turn (`turn 0`, `turn 1`, …) but it is stripped, so the digest is identical for every turn. Reproduce it with:

```python
import hashlib, json
from evals.caching.run import STABLE_SYSTEM, STABLE_WORKING_SET
stable = [
    {"role": "system", "content": STABLE_SYSTEM},
    {"role": "assistant", "content": STABLE_WORKING_SET},
]
digest = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
```

Because the digest is constant, the first turn is always a miss and every later turn is a hit. This is the entire cache simulation.

## How `LLMClient.complete` turns that usage into an `LLMResult`

For the fake’s OpenAI-shaped usage (`prompt_tokens` present, no `input_tokens`):

- `cached_tokens = _nonnegative_int(usage["prompt_tokens_details"]["cached_tokens"])` → `cached` (0 or 1200).
- `creation_tokens = _nonnegative_int(usage["cache_creation_tokens"])` → 1200 on miss, 0 on hit.
- `prompt_tokens = _nonnegative_int(usage["prompt_tokens"])` → 1200 (no `input_tokens` branch).
- Inconsistency check: `cached_tokens + creation_tokens > prompt_tokens`? For the fake, `0 + 1200 = 1200` (miss) and `1200 + 0 = 1200` (hit); never greater, so no reset.
- `uncached_tokens = prompt_tokens - cached_tokens - creation_tokens` → `0` on every turn.
- `completion_tokens = 20`.
- `cost = _valid_reported_cost(usage["cost"])` → `0.0` (the fake reports `cost: 0`). Because `cost is not None`, the pricing/`cache_cost_unknown` branch is skipped, so `cache_cost_unknown = False`.
- `latency_s = perf_counter() - perf_counter()` (see Gap 3).

`LLMResult` fields in declaration order: `message, prompt_tokens, completion_tokens, cost_usd, latency_s, cached_prompt_tokens, cache_creation_tokens, uncached_prompt_tokens, cache_cost_unknown`.

## Exported row shape (fields deliberately removed)

`measure` builds rows with `asdict(result)` then pops three keys per row:

```python
row.pop("message", None)
row.pop("uncached_prompt_tokens", None)
row.pop("cache_cost_unknown", None)
```

So each exported row contains exactly six fields, in this order:

`prompt_tokens, completion_tokens, cost_usd, latency_s, cached_prompt_tokens, cache_creation_tokens`

This matches `EXPECTED_ROWS_JSON` in `tests/evals/test_caching_rows_atomic_write.py`.

### Explicitly unavailable from the export

| Removed field | Per-turn value in the fake | Recoverable from remaining row fields? |
|---|---|---|
| `message` | `{"content": "ok"}` | No (not a measurement field) |
| `uncached_prompt_tokens` | `0` on every turn | Not by summing — see Gap 1; the summary uses a different formula |
| `cache_cost_unknown` | `False` on every turn (fake reports `cost: 0`) | No, and the summary has no aggregate for it — see Gap 2 |

## Hand-calculated example: several turns (`turns=4`)

Digest `D` is constant across all four turns (see above). `seen_prefixes` starts empty.

### Per-turn `LLMResult` (before pruning)

| turn | digest seen before? | outcome | `cached_tokens` | `cache_creation_tokens` | `prompt_tokens` | `completion_tokens` | per-turn `uncached_prompt_tokens` | `cost_usd` | `cache_cost_unknown` |
|---:|---|---|---:|---:|---:|---:|---:|---:|---|
| 0 | no | miss | 0 | 1200 | 1200 | 20 | 0 | 0.0 | False |
| 1 | yes | hit | 1200 | 0 | 1200 | 20 | 0 | 0.0 | False |
| 2 | yes | hit | 1200 | 0 | 1200 | 20 | 0 | 0.0 | False |
| 3 | yes | hit | 1200 | 0 | 1200 | 20 | 0 | 0.0 | False |

### Exported rows (after pruning)

| turn | `prompt_tokens` | `completion_tokens` | `cost_usd` | `latency_s` | `cached_prompt_tokens` | `cache_creation_tokens` |
|---:|---:|---:|---:|---:|---:|---:|
| 0 | 1200 | 20 | 0.0 | non-det. (0.0 under monkeypatch) | 0 | 1200 |
| 1 | 1200 | 20 | 0.0 | non-det. (0.0 under monkeypatch) | 1200 | 0 |
| 2 | 1200 | 20 | 0.0 | non-det. (0.0 under monkeypatch) | 1200 | 0 |
| 3 | 1200 | 20 | 0.0 | non-det. (0.0 under monkeypatch) | 1200 | 0 |

### `summarize` output

| field | formula in `summarize` | derived value |
|---|---|---:|
| `requests` | `len(results)` | 4 |
| `cache_hit_requests` | count of `cached_prompt_tokens > 0` | 3 |
| `cache_miss_requests` | `len - hits` | 1 |
| `cache_hit_rate` | `round(hits / len, 4)` | 0.75 |
| `prompt_tokens` | `sum(prompt_tokens)` | 4800 |
| `cached_prompt_tokens` | `sum(cached_prompt_tokens)` | 3600 |
| `uncached_prompt_tokens` | `sum(prompt_tokens) - sum(cached_prompt_tokens)` | 1200 |
| `cache_creation_tokens` | `sum(cache_creation_tokens)` | 1200 |

Observed result (checked-in assertion): `tests/evals/test_caching.py::test_fake_cache_measure_reports_hit_and_miss_counts` asserts `measure(4)` returns exactly this summary and that all four rows have `"message" not in row`. The exact-byte `rows.json` is asserted by `tests/evals/test_caching_rows_atomic_write.py::test_caching_rows_json_round_trips_exact_bytes` (with `time.perf_counter` monkeypatched to `100.0`, forcing `latency_s = 0.0`). The canonical `summary.json` is asserted byte-for-byte against `evals/caching/baseline/summary.json` by `tests/evals/test_caching.py::test_caching_summary_json_round_trips_exact_baseline_bytes`.

## Hand-calculated example: one turn (`turns=1`)

Derived expectation only — there is no test that calls `measure(1)` (see Gap 5).

- Turn 0: `D` not in `seen_prefixes` → miss → `cached_tokens=0`, `cache_creation_tokens=1200`.
- Per-turn `LLMResult`: `prompt_tokens=1200`, `completion_tokens=20`, `cached_prompt_tokens=0`, `cache_creation_tokens=1200`, `uncached_prompt_tokens=0`, `cost_usd=0.0`, `cache_cost_unknown=False`.
- Exported row: `{prompt_tokens: 1200, completion_tokens: 20, cost_usd: 0.0, latency_s: <non-det.>, cached_prompt_tokens: 0, cache_creation_tokens: 1200}`.
- `summarize`: `requests=1`, `cache_hit_requests=0`, `cache_miss_requests=1`, `cache_hit_rate=0.0`, `prompt_tokens=1200`, `cached_prompt_tokens=0`, `uncached_prompt_tokens=1200`, `cache_creation_tokens=1200`.

Reproduce locally:

```bash
python -c "import asyncio, json; from evals.caching.run import measure; s, r = asyncio.run(measure(1)); print(json.dumps(s, indent=2)); print(json.dumps(r, indent=2))"
```

## Invalid input outcome

`measure` begins:

```python
if turns <= 0:
    raise ValueError("turns must be positive")
```

So `measure(0)` and `measure(-2)` both raise `ValueError("turns must be positive")`. No transport is constructed, no calls are made, and no `summary`/`rows` are produced.

Observed result: `tests/evals/test_caching.py::test_cache_measurement_rejects_zero_and_negative_turns` asserts both `measure(0)` and `measure(-2)` raise `ValueError`.

## Reconciling the summary back to the exported rows

Starting only from `rows.json`, every `summarize` field can be reproduced except where noted:

| summary field | reproducible from `rows.json`? | reconstruction |
|---|---|---|
| `requests` | yes | `len(rows)` |
| `cache_hit_requests` | yes | `sum(1 for r in rows if r["cached_prompt_tokens"] > 0)` |
| `cache_miss_requests` | yes | `len(rows) - cache_hit_requests` |
| `cache_hit_rate` | yes | `round(cache_hit_requests / len(rows), 4)` (0.0 when empty) |
| `prompt_tokens` | yes | `sum(r["prompt_tokens"] for r in rows)` |
| `cached_prompt_tokens` | yes | `sum(r["cached_prompt_tokens"] for r in rows)` |
| `uncached_prompt_tokens` | yes, but only via the summary’s formula | `sum(prompt_tokens) - sum(cached_prompt_tokens)` → 1200 for 4 turns |
| `cache_creation_tokens` | yes | `sum(r["cache_creation_tokens"] for r in rows)` |

The single subtlety is `uncached_prompt_tokens` (see Gap 1): the summary computes it as `sum(prompt_tokens) - sum(cached_prompt_tokens)`, which for 4 turns is `4800 - 3600 = 1200`. The per-turn `uncached_prompt_tokens` field that was removed from the rows is defined differently (`prompt_tokens - cached_prompt_tokens - cache_creation_tokens`, i.e. `0` on every turn), so summing that field — had it been kept — would give `0`, not `1200`.

## Tested usage parsing vs. synthetic measurements

These are distinct concerns. The synthetic harness proves the measurement path end-to-end with a fake provider. The parsing tests prove `LLMClient.complete` reads real provider usage shapes; they use inline ad-hoc transports that return hardcoded `usage` dicts and never touch `FakeCacheTransport`.

| Category | What it exercises | Symbols / tests |
|---|---|---|
| Synthetic measurement | First stable-prefix call misses, repeats hit; `measure`/`summarize`/`main` produce `summary.json` + `rows.json` | `FakeCacheTransport`, `measure`, `summarize`, `main`; `test_fake_cache_measure_reports_hit_and_miss_counts`, `test_caching_rows_json_round_trips_exact_bytes`, `test_caching_summary_json_round_trips_exact_baseline_bytes`, `test_caching_summary_mid_write_crash_preserves_previous_file`, `test_caching_rows_mid_write_crash_preserves_previous_file` |
| Usage parsing (provider shapes) | OpenAI nested `prompt_tokens_details.cached_tokens`; Anthropic `cache_read_input_tokens`/`cache_creation_input_tokens` with `input_tokens` total; malformed shapes falling back to 0; inconsistent totals reset and flagged; negative/non-finite counts clamped | `LLMClient.complete`, `_nonnegative_int`, `_valid_reported_cost`; `test_openai_nested_cache_usage_is_parsed`, `test_anthropic_style_cache_usage_is_parsed`, `test_anthropic_prompt_total_includes_cached_and_created_tokens`, `test_malformed_cache_usage_shapes_fall_back_to_zero`, `test_inconsistent_cache_totals_are_priced_uncached_and_flagged`, `test_negative_token_counts_never_undercharge`, `test_nonfinite_cache_counts_are_conservative` |
| Pricing (separate from measurement) | Cache read/write prices, unknown-price conservative fallback, OpenRouter field validation, negative reported cost fallback | `Pricing`, `Price`, `_valid_cache_price`; `test_openai_cached_tokens_are_priced_as_cache_reads`, `test_anthropic_cache_read_and_creation_are_separate`, `test_unknown_cache_price_is_conservative_and_explicit`, `test_pricing_reads_and_validates_openrouter_cache_price_fields`, `test_negative_reported_cost_falls_back_to_conservative_pricing` |
| Invalid input | `measure` rejects non-positive turn counts | `test_cache_measurement_rejects_zero_and_negative_turns` |
| Edge summary | `summarize([])` returns `cache_hit_rate = 0.0` | `test_summarize_empty_and_missing_cache_fields` |

Note: the synthetic `FakeCacheTransport` reports `cost: 0`, so `LLMClient.complete` takes the reported-cost path and `cache_cost_unknown` is always `False` for the fake. The parsing/pricing tests exercise the fallback path that the fake never triggers.

## Gaps and flags

1. **`uncached_prompt_tokens` definitional mismatch.** The summary field is `sum(prompt_tokens) - sum(cached_prompt_tokens)` (1200 for 4 turns). The per-turn `LLMResult.uncached_prompt_tokens` is `prompt_tokens - cached_prompt_tokens - cache_creation_tokens` (0 on every turn). The per-turn field is removed from rows, so the only way to reproduce the summary value is the summary’s own formula. A reader summing a hypothetical per-turn uncached column would get 0, not 1200. This is by design (the summary groups cache-creation tokens under “uncached”; the per-turn field prices them separately), but it is the main reconciliation trap.
2. **`cache_cost_unknown` is lost.** It is popped from rows and has no aggregate in `summarize`. From `summary.json` + `rows.json` alone you cannot tell whether any turn had unknown cache pricing. For the fake it is always `False`, but the export cannot prove that.
3. **`latency_s` is non-deterministic.** It is `perf_counter() - perf_counter()` from `LLMClient.complete`. `tests/evals/test_caching_rows_atomic_write.py::test_caching_rows_json_round_trips_exact_bytes` monkeypatches `time.perf_counter` to `100.0` to force `latency_s = 0.0`; without that monkeypatch the exact `rows.json` bytes are not reproducible. `summary.json` contains no latency field, so its exact bytes are reproducible without the monkeypatch (as `test_caching_summary_json_round_trips_exact_baseline_bytes` shows).
4. **`evals/caching/baseline/summary.json` was not in the supplied file excerpt.** Its content is derived here from the assertion in `test_fake_cache_measure_reports_hit_and_miss_counts` together with `main`’s `json.dumps(summary, indent=2) + "\n"`. The derived content is the 4-turn summary table above. Confirm against the checked-in file before relying on exact bytes.
5. **Only `turns=4` is directly asserted among positive turn counts.** `measure(1)` (and 2, 3, 5, …) are derived expectations, not observed results. `test_fake_cache_measure_reports_hit_and_miss_counts`, `test_caching_rows_json_round_trips_exact_bytes`, and `test_caching_summary_json_round_trips_exact_baseline_bytes` all use the default `--turns 4` (or `measure(4)`). Run the one-turn reproduction command above to confirm.
6. **`summarize([])`** is only asserted for `cache_hit_rate == 0.0`; the rest of the empty-summary dict is not asserted by `test_summarize_empty_and_missing_cache_fields`.

## Minimal reproduction commands

```bash
# 4-turn canonical case (matches baseline + EXPECTED_ROWS_JSON up to latency_s)
python -m evals.caching.run --turns 4 --out /tmp/cache-4
# 1-turn derived case (no checked-in baseline)
python -m evals.caching.run --turns 1 --out /tmp/cache-1
# Invalid input (raises ValueError, writes nothing)
python -c "import asyncio; from evals.caching.run import measure; asyncio.run(measure(0))"
```

No model keys are required. `FakeCacheTransport` is invoked through `LLMClient("openai:fake-cache", …)` but never makes a network call.
