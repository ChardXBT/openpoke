import asyncio
import io
import json
import os
import pathlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.harness import report, runner
from evals.harness.grade import summarize


def _row(model="café-model"):
    return {
        "setup": "ours",
        "model": model,
        "split": "dev",
        "size": 30,
        "scenario_id": "s0",
        "family": 1,
        "rep": 0,
        "gold_kind": "agent",
        "outcome": "correct",
        "prompt_tokens": 1000,
        "cost_usd": 0.001,
        "latency_s": 1.0,
    }


def _write_report_fixture(run: Path) -> list[dict]:
    run.mkdir()
    rows = [_row()]
    (run / "rows.jsonl").write_text(json.dumps(rows[0]) + "\n", encoding="utf-8")
    return rows


def _temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))


def _install_partial_writer(monkeypatch, marker: bytes) -> None:
    text_marker = marker.decode("utf-8")
    accessor = getattr(pathlib.Path, "_accessor", None)
    real_accessor_open = accessor.open if accessor is not None else None
    real_io_open = io.open
    real_fdopen = os.fdopen

    def is_write_mode(mode):
        return any(flag in mode for flag in ("w", "a", "+"))

    class PartialWriter:
        def __init__(self, handle):
            self.handle = handle

        def write(self, text):
            if isinstance(text, str) and text.startswith(text_marker):
                self.handle.write(text[:9])
                self.handle.flush()
                raise OSError("simulated crash during write")
            return self.handle.write(text)

        def flush(self):
            return self.handle.flush()

        def fileno(self):
            return self.handle.fileno()

        def close(self):
            return self.handle.close()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.handle.close()
            return False

    def accessor_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None):
        handle = real_accessor_open(file, mode, buffering, encoding, errors, newline)
        if is_write_mode(mode):
            return PartialWriter(handle)
        return handle

    def io_open(file, mode="r", *args, **kwargs):
        handle = real_io_open(file, mode, *args, **kwargs)
        if is_write_mode(mode):
            return PartialWriter(handle)
        return handle

    def fdopen(descriptor, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        handle = real_fdopen(descriptor, *args, **kwargs)
        if is_write_mode(mode):
            return PartialWriter(handle)
        return handle

    if accessor is not None:
        monkeypatch.setattr(accessor, "open", accessor_open)
    monkeypatch.setattr(io, "open", io_open)
    monkeypatch.setattr(os, "fdopen", fdopen)


@pytest.mark.parametrize(
    ("filename", "marker"),
    [("summary.md", b"# Agent-overload eval results"), ("summary.json", b'{\n  "ours|')],
)
def test_report_output_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch, filename, marker):
    source = tmp_path / "source"
    _write_report_fixture(source)
    out = tmp_path / "out"
    out.mkdir()
    old = {name: f"old {name}\n".encode("utf-8") for name in ("summary.md", "summary.json")}
    for name, content in old.items():
        (out / name).write_bytes(content)
    monkeypatch.setattr(report, "charts", lambda rows, out, model=None: [])
    _install_partial_writer(monkeypatch, marker)

    with pytest.raises(OSError, match="simulated crash during write"):
        report.main([str(source), "--out", str(out)])

    assert (out / filename).read_bytes() == old[filename]
    assert _temporary_files(out) == []


class _NoSpendClient:
    model = "café-model"
    budget = SimpleNamespace(spent=lambda: 0.0)


def test_runner_summary_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    out = tmp_path / "run"
    out.mkdir()
    old = b'{"old": true}'
    (out / "summary.json").write_bytes(old)
    _install_partial_writer(monkeypatch, b'{')

    with pytest.raises(OSError, match="simulated crash during write"):
        asyncio.run(runner.run([], "dev", [], _NoSpendClient(), out, log=lambda message: None))

    assert (out / "summary.json").read_bytes() == old
    assert _temporary_files(out) == []


def test_runner_config_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    out = tmp_path / "run"
    out.mkdir()
    old = b'{"old": true}'
    (out / "config.json").write_bytes(old)
    _install_partial_writer(monkeypatch, b'{\n  "setups":')

    argv = ["--setups", "", "--sizes", "", "--model", "café-model", "--out", str(out)]
    with pytest.raises(OSError, match="simulated crash during write"):
        runner.main(argv)

    assert (out / "config.json").read_bytes() == old
    assert _temporary_files(out) == []


def test_report_output_round_trips_exact_bytes_and_leaves_no_temp_files(tmp_path, monkeypatch):
    source = tmp_path / "source"
    rows = _write_report_fixture(source)
    out = tmp_path / "out"
    monkeypatch.setattr(report, "charts", lambda rows, out, model=None: [])

    assert report.main([str(source), "--out", str(out)]) == 0

    assert (out / "summary.md").read_bytes() == report.summary_markdown(rows).encode("utf-8")
    expected_json = json.dumps(summarize(rows), indent=2, default=str)
    assert (out / "summary.json").read_bytes() == expected_json.encode("utf-8")
    assert "\\u00e9" in (out / "summary.json").read_text(encoding="utf-8")
    assert _temporary_files(out) == []


def test_runner_summary_round_trips_exact_bytes_and_leaves_no_temp_files(tmp_path, monkeypatch):
    out = tmp_path / "run"
    row = _row()

    async def fake_run_turn(setup, world, scenario, client, rep, workdir):
        return row

    monkeypatch.setattr(runner, "run_turn", fake_run_turn)
    world = SimpleNamespace(size=30)
    scenario = SimpleNamespace(family=1)
    asyncio.run(
        runner.run(
            [SimpleNamespace(name="ours")],
            "dev",
            [30],
            _NoSpendClient(),
            out,
            world_factory=lambda size, seed: world,
            scenario_factory=lambda w: [scenario],
            log=lambda message: None,
        )
    )

    expected_json = json.dumps(summarize([row]), indent=2, default=str)
    assert (out / "summary.json").read_bytes() == expected_json.encode("utf-8")
    assert "\\u00e9" in (out / "summary.json").read_text(encoding="utf-8")
    assert _temporary_files(out) == []


def test_runner_config_round_trips_exact_bytes_and_leaves_no_temp_files(tmp_path):
    out = tmp_path / "run"
    argv = ["--setups", "", "--sizes", "", "--model", "café-model", "--out", str(out)]

    assert runner.main(argv) == 0

    expected_args = {
        "setups": "",
        "split": "dev",
        "sizes": "",
        "model": "café-model",
        "reps": 1,
        "concurrency": 8,
        "limit": None,
        "sample": None,
        "families": "",
        "max_usd": 5.0,
        "max_tokens": 1024,
        "out": str(out),
    }
    expected = json.dumps(expected_args, indent=2)
    assert (out / "config.json").read_bytes() == expected.encode("utf-8")
    assert "\\u00e9" in (out / "config.json").read_text(encoding="utf-8")
    assert _temporary_files(out) == []


def test_jsonl_report_reader_raises_on_corrupt_partial_line(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "rows.jsonl").write_text('{"complete": true}\n{"truncated"', encoding="utf-8")

    with pytest.raises(json.JSONDecodeError):
        report.load_rows([run])


def test_jsonl_results_reader_raises_on_corrupt_partial_line(tmp_path, monkeypatch):
    from evals.results import assemble

    run = tmp_path / "run"
    run.mkdir()
    (run / "rows.jsonl").write_text('{"complete": true}\n{"truncated"', encoding="utf-8")
    monkeypatch.setattr(assemble, "RUNS", tmp_path)

    with pytest.raises(json.JSONDecodeError):
        assemble._rows("run")
