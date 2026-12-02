"""Regression coverage for atomic prompt-cache row artifact writes."""

import tempfile
import json
import os
import time
from pathlib import Path

import pytest

from evals.caching.run import main


class PartialWriter:
    def __init__(self, handle):
        self.handle = handle

    def write(self, text):
        self.handle.write(text[:9])
        self.handle.flush()
        raise OSError("simulated crash during write")

    def flush(self):
        self.handle.flush()

    def fileno(self):
        return self.handle.fileno()

    def close(self):
        self.handle.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.handle.close()
        return False


def install_partial_write_crash(monkeypatch, target: Path) -> None:
    real_fdopen = os.fdopen
    real_mkstemp = tempfile.mkstemp
    real_write_text = Path.write_text
    temporary_paths = {}

    def recording_mkstemp(*args, **kwargs):
        descriptor, name = real_mkstemp(*args, **kwargs)
        temporary_paths[descriptor] = Path(name)
        return descriptor, name

    monkeypatch.setattr(tempfile, "mkstemp", recording_mkstemp)

    def partial_write_text(self, data, *args, **kwargs):
        if Path(self) == Path(target):
            real_write_text(self, data[:9], *args, **kwargs)
            raise OSError("simulated crash during write")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", partial_write_text)

    def is_write(args, kwargs) -> bool:
        mode = kwargs.get("mode", args[1] if len(args) > 1 else "r")
        return any(flag in mode for flag in ("w", "a", "x", "+"))

    def fdopen_maybe_partial(*args, **kwargs):
        handle = real_fdopen(*args, **kwargs)
        descriptor = args[0]
        temporary = temporary_paths.get(descriptor)
        is_target_temporary = (
            temporary is not None
            and temporary.parent == target.parent
            and temporary.name.startswith(f".{target.name}.")
            and temporary.name.endswith(".tmp")
        )
        if is_target_temporary and is_write(args, kwargs):
            return PartialWriter(handle)
        return handle

    monkeypatch.setattr(os, "fdopen", fdopen_maybe_partial)


def temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))


def test_caching_rows_json_round_trips_exact_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "perf_counter", lambda: 100.0)

    assert main(["--out", str(tmp_path)]) == 0

    expected_rows = [
        {
            "prompt_tokens": 1200,
            "completion_tokens": 20,
            "cost_usd": 0.0,
            "latency_s": 0.0,
            "cached_prompt_tokens": 0,
            "cache_creation_tokens": 1200,
        },
        {
            "prompt_tokens": 1200,
            "completion_tokens": 20,
            "cost_usd": 0.0,
            "latency_s": 0.0,
            "cached_prompt_tokens": 1200,
            "cache_creation_tokens": 0,
        },
        {
            "prompt_tokens": 1200,
            "completion_tokens": 20,
            "cost_usd": 0.0,
            "latency_s": 0.0,
            "cached_prompt_tokens": 1200,
            "cache_creation_tokens": 0,
        },
        {
            "prompt_tokens": 1200,
            "completion_tokens": 20,
            "cost_usd": 0.0,
            "latency_s": 0.0,
            "cached_prompt_tokens": 1200,
            "cache_creation_tokens": 0,
        },
    ]
    assert (tmp_path / "rows.json").read_text(encoding="utf-8") == json.dumps(expected_rows, indent=2) + "\n"
    assert json.loads((tmp_path / "rows.json").read_text(encoding="utf-8")) == expected_rows
    assert temporary_files(tmp_path) == []


def test_caching_rows_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "rows.json"
    original = b'{"old": "rows"}\n'
    target.write_bytes(original)
    install_partial_write_crash(monkeypatch, target)

    with pytest.raises(OSError, match="simulated crash during write"):
        main(["--out", str(tmp_path)])

    assert target.read_bytes() == original
    assert temporary_files(tmp_path) == []
