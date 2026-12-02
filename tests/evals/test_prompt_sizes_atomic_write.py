"""Regression tests for atomic prompt-size artifact writes."""

import io
import json
import os
import runpy
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "evals" / "harness" / "prompt_sizes.py"
OUTPUT = Path("evals") / "results" / "prompt_sizes.json"


def _install_fast_offline_world(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TEMP", str(tmp_path))

    generate = types.ModuleType("evals.world.generate")
    generate.build_world = lambda size, seed: {"size": size, "seed": seed}

    scenarios = types.ModuleType("evals.world.scenarios")
    scenarios.build_scenarios = lambda world: [object() for _ in range(6)]

    class FastSetup:
        def prepare(self, world, scenario, temp_dir):
            return SimpleNamespace(prompt_chars=35)

    runner = types.ModuleType("evals.harness.runner")
    runner.make_setup = lambda name: FastSetup()

    monkeypatch.setitem(sys.modules, "evals.world.generate", generate)
    monkeypatch.setitem(sys.modules, "evals.world.scenarios", scenarios)
    monkeypatch.setitem(sys.modules, "evals.harness.runner", runner)


def _run_prompt_sizes(monkeypatch, tmp_path: Path) -> Path:
    _install_fast_offline_world(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    runpy.run_path(str(SCRIPT), run_name="__main__")
    return tmp_path / OUTPUT


def _temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))


def _install_partial_writer(monkeypatch) -> None:
    real_io_open = io.open
    real_fdopen = os.fdopen

    class PartialWriter:
        def __init__(self, handle):
            self.handle = handle

        def write(self, text):
            self.handle.write(text[:9])
            self.handle.flush()
            raise OSError("simulated crash during write")

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.handle.close()
            return False

    def partial_io_open(file, mode="r", *args, **kwargs):
        handle = real_io_open(file, mode, *args, **kwargs)
        if any(flag in mode for flag in ("w", "a", "+")):
            return PartialWriter(handle)
        return handle

    def partial_fdopen(descriptor, *args, **kwargs):
        return PartialWriter(real_fdopen(descriptor, *args, **kwargs))

    monkeypatch.setattr(io, "open", partial_io_open)
    monkeypatch.setattr(os, "fdopen", partial_fdopen)


def test_prompt_sizes_mid_write_crash_preserves_previous_file(monkeypatch, tmp_path):
    original = b'{"previous": "complete artifact"}\n'
    output_parent = tmp_path / OUTPUT.parent
    output_parent.mkdir(parents=True)
    (tmp_path / OUTPUT).write_bytes(original)

    _install_partial_writer(monkeypatch)
    with pytest.raises(OSError, match="simulated crash during write"):
        _run_prompt_sizes(monkeypatch, tmp_path)

    assert (tmp_path / OUTPUT).read_bytes() == original
    assert _temporary_files(output_parent) == []


def test_prompt_sizes_round_trips_exact_bytes(monkeypatch, tmp_path):
    output = _run_prompt_sizes(monkeypatch, tmp_path)

    expected = {
        f"{name}|{size}": 10
        for size in (30, 200, 1000, 5000, 20000)
        for name in ("b0", "b1", "b2-lexical", "ours")
    }
    exact_bytes = json.dumps(expected, indent=2).encode("utf-8")
    assert output.read_bytes() == exact_bytes
    assert not output.read_bytes().endswith(b"\n")
    assert _temporary_files(output.parent) == []
