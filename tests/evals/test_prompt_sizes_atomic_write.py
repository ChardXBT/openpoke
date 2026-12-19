import builtins
import io
import json
import os
import runpy
import statistics
from pathlib import Path
from types import SimpleNamespace

import pytest

import evals.harness.runner as runner
import evals.world.generate as generate
import evals.world.scenarios as scenarios


class _FakeSetup:
    def __init__(self, name):
        self.name = name

    def prepare(self, world, scenario, temp_dir):
        return SimpleNamespace(prompt_chars=350 + len(self.name) * 35 + scenario.index * 7)


def _run_prompt_sizes(monkeypatch, tmp_path):
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(generate, "build_world", lambda size, seed: {"size": size, "seed": seed})
    monkeypatch.setattr(
        scenarios,
        "build_scenarios",
        lambda world: [SimpleNamespace(family=f"fam-{i}", index=i) for i in range(6)],
    )
    monkeypatch.setattr(runner, "make_setup", lambda name: _FakeSetup(name))
    runpy.run_module("evals.harness.prompt_sizes", run_name="__main__")


def _expected_output_bytes():
    expected = {}
    for size in (30, 200, 1000, 5000, 20000):
        for name in ("b0", "b1", "b2-lexical", "ours"):
            chars = [350 + len(name) * 35 + scenario * 7 for scenario in range(6)]
            expected[f"{name}|{size}"] = round(statistics.fmean(chars) / 3.5)
    return json.dumps(expected, indent=2).encode("utf-8")


def _temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))


class _PartialWriter:
    def __init__(self, handle):
        self.handle = handle

    def write(self, text):
        self.handle.write(text[:9])
        self.handle.flush()
        raise OSError("simulated crash during write")

    def flush(self):
        self.handle.flush()

    def close(self):
        self.handle.close()

    def fileno(self):
        return self.handle.fileno()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.handle.close()
        return False


def _install_partial_writer(monkeypatch):
    real_open = builtins.open
    real_fdopen = os.fdopen

    def partial_open(file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        if any(flag in mode for flag in ("w", "a", "+")):
            return _PartialWriter(handle)
        return handle

    def partial_fdopen(descriptor, mode="r", *args, **kwargs):
        handle = real_fdopen(descriptor, mode, *args, **kwargs)
        if isinstance(handle, _PartialWriter):
            return handle
        if any(flag in mode for flag in ("w", "a", "+")):
            return _PartialWriter(handle)
        return handle

    monkeypatch.setattr(builtins, "open", partial_open)
    monkeypatch.setattr(io, "open", partial_open)
    if getattr(Path, "_accessor", None) is not None:
        monkeypatch.setattr(Path._accessor, "open", partial_open)
    monkeypatch.setattr(os, "fdopen", partial_fdopen)


def test_prompt_sizes_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    results = tmp_path / "evals" / "results"
    results.mkdir(parents=True)
    target = results / "prompt_sizes.json"
    original = b'{"existing": "complete"}\n'
    target.write_bytes(original)
    _install_partial_writer(monkeypatch)

    with pytest.raises(OSError, match="simulated crash during write"):
        _run_prompt_sizes(monkeypatch, tmp_path)

    assert target.read_bytes() == original
    assert _temporary_files(results) == []


def test_prompt_sizes_round_trips_exact_bytes_and_leaves_no_temp_files(tmp_path, monkeypatch):
    results = tmp_path / "evals" / "results"
    results.mkdir(parents=True)

    _run_prompt_sizes(monkeypatch, tmp_path)

    expected = _expected_output_bytes()
    assert (results / "prompt_sizes.json").read_bytes() == expected
    assert not expected.endswith(b"\n")
    assert _temporary_files(results) == []


def test_prompt_sizes_failed_write_leaves_no_temp_files(tmp_path, monkeypatch):
    results = tmp_path / "evals" / "results"
    results.mkdir(parents=True)
    _install_partial_writer(monkeypatch)

    with pytest.raises(OSError, match="simulated crash during write"):
        _run_prompt_sizes(monkeypatch, tmp_path)

    assert not (results / "prompt_sizes.json").exists()
    assert _temporary_files(results) == []
