"""Compute first-call prompt sizes for every setup and size (offline). Writes evals/results/prompt_sizes.json.

The sample uses the first scenario from each family so every routing turn shape is represented.
The work directory defaults to the standard system temporary directory.

    python -m evals.harness.prompt_sizes
"""
import os, sys, json, statistics, tempfile
sys.path.insert(0, os.getcwd())
from pathlib import Path
from evals.world.generate import build_world
from evals.world.scenarios import build_scenarios
from evals.harness.runner import make_setup
from evals.harness.atomic_write import write_text_atomic


def one_per_family(scenarios):
    representatives = []
    seen = set()
    for scenario in scenarios:
        if scenario.family not in seen:
            seen.add(scenario.family)
            representatives.append(scenario)
    return representatives


def write_prompt_sizes(text, path):
    write_text_atomic(path, text, encoding="utf-8")


def main():
    out = {}
    for size in (30, 200, 1000, 5000, 20000):
        w = build_world(size, 2); sc = one_per_family(build_scenarios(w))
        for name in ("b0", "b1", "b2-lexical", "ours"):
            setup = make_setup(name)
            chars = [setup.prepare(w, s, Path(tempfile.gettempdir())).prompt_chars for s in sc]
            out[f"{name}|{size}"] = round(statistics.fmean(chars) / 3.5)
            print(f"{name:<11} {size:>6}  ~{out[f'{name}|{size}']:>8,} tokens per call (first call, estimated)", flush=True)
    write_prompt_sizes(json.dumps(out, indent=2), Path("evals/results/prompt_sizes.json"))


if __name__ == "__main__":
    main()
