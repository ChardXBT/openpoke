"""Regression tests for representative, self-contained prompt-size generation."""

import runpy
import sys
import types
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "evals" / "harness" / "prompt_sizes.py"
OUTPUT = Path("evals") / "results" / "prompt_sizes.json"
SIZES = (30, 200, 1000, 5000, 20000)
SETUP_COUNT = 4


def _install_fast_offline_world(monkeypatch, families, tmp_path, use_temp=True):
    if use_temp:
        monkeypatch.setenv("TEMP", str(tmp_path))

    generate = types.ModuleType("evals.world.generate")
    generate.build_world = lambda size, seed: {"size": size, "seed": seed}

    scenario_objects = [
        SimpleNamespace(id=f"scenario-{index}", family=family)
        for index, family in enumerate(families)
    ]
    scenarios = types.ModuleType("evals.world.scenarios")
    scenarios.build_scenarios = lambda world: scenario_objects

    calls = []

    class FastSetup:
        def prepare(self, world, scenario, temp_dir):
            calls.append((world["size"], scenario.id, scenario.family, Path(temp_dir)))
            return SimpleNamespace(prompt_chars=35)

    runner = types.ModuleType("evals.harness.runner")
    runner.make_setup = lambda name: FastSetup()

    monkeypatch.setitem(sys.modules, "evals.world.generate", generate)
    monkeypatch.setitem(sys.modules, "evals.world.scenarios", scenarios)
    monkeypatch.setitem(sys.modules, "evals.harness.runner", runner)
    return calls


def _run_prompt_sizes(monkeypatch, tmp_path, families, use_temp=True):
    calls = _install_fast_offline_world(monkeypatch, families, tmp_path, use_temp)
    monkeypatch.chdir(tmp_path)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    return calls, tmp_path / OUTPUT


def test_prompt_sizes_sample_covers_every_scenario_family(monkeypatch, tmp_path):
    families = [
        1, 1, 1, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 5, 5, 5,
        6, 6, 6, 7, 7, 7, 8, 8, 8, 9, 9, 9, 10, 10, 10,
    ]

    calls, _ = _run_prompt_sizes(monkeypatch, tmp_path, families)

    assert {family for _, _, family, _ in calls} == set(range(1, 11))


def test_prompt_sizes_runs_without_temp_environment(monkeypatch, tmp_path):
    for key in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.delenv(key, raising=False)

    calls, output = _run_prompt_sizes(monkeypatch, tmp_path, [1, 2], use_temp=False)

    assert calls
    assert all(temp_dir.exists() for _, _, _, temp_dir in calls)
    assert output.exists()


def test_prompt_sizes_sample_handles_duplicate_and_out_of_order_families(monkeypatch, tmp_path):
    calls, _ = _run_prompt_sizes(monkeypatch, tmp_path, [2, 1, 2, 3, 1])

    grouped = {}
    for size, scenario_id, family, _ in calls:
        grouped.setdefault(size, []).append((scenario_id, family))
    expected = [("scenario-0", 2), ("scenario-1", 1), ("scenario-3", 3)] * SETUP_COUNT
    assert len(grouped) == len(SIZES)
    assert all(selected == expected for selected in grouped.values())


def test_prompt_sizes_sample_stays_bounded_for_huge_family_rosters(monkeypatch, tmp_path):
    families = [family for _ in range(100) for family in range(1, 11)]

    calls, _ = _run_prompt_sizes(monkeypatch, tmp_path, families)

    assert len(calls) == len(SIZES) * SETUP_COUNT * 10
