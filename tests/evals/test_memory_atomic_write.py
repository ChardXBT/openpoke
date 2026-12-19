"""Atomic persistence regression tests for the personal-memory eval outputs."""

import asyncio
import json
import os
import threading
import time
from pathlib import Path

import pytest

from evals.harness.llm import Budget, LLMResult
from evals.memory import run as mem
from evals.memory.cases import CASES

BY_ID = {c["id"]: c for c in CASES}


def _atomic_module():
    from evals.harness import atomic_write

    return atomic_write


def _temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir() if path.name.startswith(".") and path.name.endswith(".tmp"))


def _install_partial_fd_writer(monkeypatch) -> None:
    real_write = os.write

    class PartialFDWriter:
        def __init__(self, descriptor, closefd=True):
            self.descriptor = descriptor
            self.closefd = closefd

        def write(self, text):
            data = text.encode("utf-8") if isinstance(text, str) else text
            real_write(self.descriptor, data[:9])
            raise OSError("simulated crash during write")

        def flush(self):
            pass

        def fileno(self):
            return self.descriptor

        def close(self):
            if self.closefd:
                os.close(self.descriptor)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.close()
            return False

    monkeypatch.setattr(
        os,
        "fdopen",
        lambda descriptor, *args, **kwargs: PartialFDWriter(descriptor, closefd=kwargs.get("closefd", True)),
    )


def test_atomic_write_failure_preserves_old_file_and_cleans_temp(tmp_path, monkeypatch):
    atomic_write = _atomic_module()
    target = tmp_path / "summary.json"
    original = b'{"old": true}'
    target.write_bytes(original)
    _install_partial_fd_writer(monkeypatch)

    with pytest.raises(OSError, match="simulated crash during write"):
        atomic_write.write_text_atomic(target, '{"new": true}')

    assert target.read_bytes() == original
    assert [path.name for path in tmp_path.iterdir()] == [target.name]


def test_atomic_write_round_trips_empty_unicode_and_huge_text(tmp_path):
    atomic_write = _atomic_module()
    target = tmp_path / "summary.json"
    payloads = [
        "",
        "café schedule — 東京\n",
        json.dumps({"items": ["x" * 1000] * 100}, ensure_ascii=False),
    ]

    for content in payloads * 2:
        atomic_write.write_text_atomic(target, content)
        assert target.read_text(encoding="utf-8") == content

    assert _temporary_files(tmp_path) == []


def test_atomic_write_retries_replace_permission_error(tmp_path, monkeypatch):
    atomic_write = _atomic_module()
    target = tmp_path / "summary.json"
    target.write_text('{"old": true}', encoding="utf-8")
    real_replace = os.replace
    attempts = 0
    sleeps = []

    def flaky_replace(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("simulated reader lock")
        return real_replace(source, destination)

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(atomic_write.time, "sleep", lambda seconds: sleeps.append(seconds))

    atomic_write.write_text_atomic(target, '{"new": true}')

    assert attempts == 3
    assert len(sleeps) == 2
    assert all(seconds > 0 for seconds in sleeps)
    assert target.read_text(encoding="utf-8") == '{"new": true}'
    assert _temporary_files(tmp_path) == []


def test_atomic_write_exhausted_replace_retries_preserve_old_file(tmp_path, monkeypatch):
    atomic_write = _atomic_module()
    target = tmp_path / "summary.json"
    original = b'{"old": true}'
    target.write_bytes(original)
    attempts = 0
    sleeps = []

    def locked_replace(source, destination):
        nonlocal attempts
        attempts += 1
        raise PermissionError("simulated persistent reader lock")

    monkeypatch.setattr(os, "replace", locked_replace)
    monkeypatch.setattr(atomic_write.time, "sleep", lambda seconds: sleeps.append(seconds))

    with pytest.raises(PermissionError, match="persistent reader lock"):
        atomic_write.write_text_atomic(target, '{"new": true}')

    assert attempts == 5
    assert len(sleeps) == 4
    assert target.read_bytes() == original
    assert _temporary_files(tmp_path) == []


def test_concurrent_readers_never_see_a_partial_file(tmp_path):
    atomic_write = _atomic_module()
    target = tmp_path / "summary.json"
    first = json.dumps({"value": "first", "padding": "x" * 3000}, indent=2)
    second = json.dumps({"value": "second", "padding": "y" * 1800}, indent=2)
    valid = {first.encode("utf-8"), second.encode("utf-8")}
    target.write_text(first, encoding="utf-8", newline="")
    stop = threading.Event()
    errors = []

    def write_repeatedly():
        try:
            for iteration in range(40):
                atomic_write.write_text_atomic(target, second if iteration % 2 else first)
        finally:
            stop.set()

    def read_repeatedly():
        while not stop.is_set():
            try:
                content = target.read_bytes()
            except FileNotFoundError:
                errors.append(b"missing")
                continue
            except PermissionError:
                if os.name != "nt":
                    raise
                continue
            if content not in valid:
                errors.append(content[:200])
            if os.name == "nt":
                time.sleep(0.001)

    writer = threading.Thread(target=write_repeatedly)
    readers = [threading.Thread(target=read_repeatedly) for _ in range(3)]
    writer.start()
    for reader in readers:
        reader.start()
    writer.join()
    for reader in readers:
        reader.join()

    assert errors == []
    assert target.read_bytes() in valid
    assert _temporary_files(tmp_path) == []


class FakeMemoryClient:
    def __init__(self, model):
        self.model = model

    async def complete(self, system, messages, tools):
        return LLMResult({"content": '{"facts": []}'}, 10, 10, 0.0, 0.01)


def test_memory_eval_run_uses_atomic_writes_and_preserves_output_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(mem, "budget_for", lambda model: Budget(10.0, tmp_path / "provider-ledger.json"))
    monkeypatch.setattr(mem, "_Client", lambda model, budget, max_tokens: FakeMemoryClient(model))
    real_write_text_atomic = mem.write_text_atomic
    written = []

    def spy_write_text_atomic(path, content):
        written.append(Path(path).name)
        return real_write_text_atomic(path, content)

    monkeypatch.setattr(mem, "write_text_atomic", spy_write_text_atomic)
    out = tmp_path / "memory-run"

    summary = asyncio.run(mem.run(["fake-model"], ["v2"], 1, 1.0, out, cases=[BY_ID["c5"]]))

    assert written == ["summary.json", "report.md"]
    assert (out / "summary.json").read_bytes() == json.dumps(summary, indent=2).encode("utf-8")
    assert (out / "report.md").read_bytes() == (mem.report(summary) + "\n").encode("utf-8")
    assert json.loads((out / "summary.json").read_text(encoding="utf-8")) == summary
    assert _temporary_files(out) == []
