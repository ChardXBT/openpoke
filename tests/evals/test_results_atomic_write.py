import io
import json
import os
import time
import threading
from pathlib import Path

import pytest

from evals.results import assemble


def _row(iteration=0, scenario="s0", padding=""):
    return {
        "setup": "ours",
        "model": "m",
        "split": "dev",
        "size": 30,
        "scenario_id": scenario,
        "family": 1,
        "rep": 0,
        "gold_kind": "agent",
        "outcome": "correct",
        "prompt_tokens": 1000,
        "cost_usd": 0.001,
        "latency_s": 1.0,
        "iteration": iteration,
        "padding": padding,
    }


def _rows(iteration=0, count=8, padding=""):
    return [_row(iteration, f"s{i}", padding) for i in range(count)]


def _use_fast_output(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(assemble, "RESULTS", tmp_path)
    monkeypatch.setattr(assemble, "summary_markdown", lambda rows: "# test summary\n")
    monkeypatch.setattr(assemble, "charts", lambda rows, out, model=None: [])
    return tmp_path / "cell"


def _temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))


def _install_partial_writer(monkeypatch) -> None:
    real_io_open = io.open
    real_write = os.write

    class PartialFDWriter:
        def __init__(self, descriptor, *, closefd=True):
            self.descriptor = descriptor
            self.closefd = closefd

        def write(self, text):
            real_write(self.descriptor, text.encode("utf-8")[:9])
            raise OSError("simulated crash during write")

        def flush(self):
            pass

        def fileno(self):
            return self.descriptor

        def __enter__(self):
            return self

        def close(self):
            if self.closefd:
                os.close(self.descriptor)

        def __exit__(self, exc_type, exc, traceback):
            self.close()
            return False

    class PartialIOWriter:
        def __init__(self, file, mode="r", *args, **kwargs):
            self.handle = real_io_open(file, mode, *args, **kwargs)

        def write(self, text):
            self.handle.write(text[:9])
            self.handle.flush()
            raise OSError("simulated crash during write")

        def flush(self):
            self.handle.flush()

        def fileno(self):
            return self.handle.fileno()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.handle.close()
            return False

    def partial_io_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in ("w", "a", "+")):
            return PartialIOWriter(file, mode, *args, **kwargs)
        return real_io_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", lambda descriptor, *args, **kwargs: PartialFDWriter(descriptor, closefd=kwargs.get("closefd", True)))
    monkeypatch.setattr(io, "open", partial_io_open)


def test_results_write_mid_write_crash_preserves_previous_files(tmp_path, monkeypatch):
    out = _use_fast_output(tmp_path, monkeypatch)
    out.mkdir(parents=True)
    original_rows = b'{"old": "rows"}\n'
    original_summary = b"old summary\n"
    (out / "rows.jsonl").write_bytes(original_rows)
    (out / "summary.md").write_bytes(original_summary)
    _install_partial_writer(monkeypatch)

    with pytest.raises(OSError, match="simulated crash during write"):
        assemble.write("cell", _rows())

    assert (out / "rows.jsonl").read_bytes() == original_rows
    assert (out / "summary.md").read_bytes() == original_summary
    assert _temporary_files(out) == []


def test_results_write_round_trips_byte_compatible_rows_and_summary(tmp_path, monkeypatch):
    out = _use_fast_output(tmp_path, monkeypatch)
    rows = _rows(count=2)
    rows[0]["padding"] = "café — 東京"

    assemble.write("cell", rows)

    expected_rows = "\n".join(json.dumps(row, default=str) for row in rows) + "\n"
    legacy = tmp_path / "legacy-format.jsonl"
    legacy.write_text(expected_rows, encoding="utf-8", newline="")
    assert (out / "rows.jsonl").read_bytes() == legacy.read_bytes()
    assert json.loads((out / "rows.jsonl").read_text(encoding="utf-8").splitlines()[0]) == rows[0]
    assert (out / "summary.md").read_text(encoding="utf-8") == "# test summary\n"
    assert _temporary_files(out) == []


class _ChunkedWriteState:
    def __init__(self):
        self.partial_written = threading.Event()
        self.allow_rest = threading.Event()
        self.chunked = False


def _install_chunked_writer(monkeypatch, state: _ChunkedWriteState) -> None:
    real_io_open = io.open
    real_write = os.write

    def split_write(text, write_once, flush=None):
        if not state.chunked and len(text) > 100:
            state.chunked = True
            half = len(text) // 2
            write_once(text[:half])
            if flush:
                flush()
            state.partial_written.set()
            if not state.allow_rest.wait(3):
                raise RuntimeError("test reader did not release the writer")
            write_once(text[half:])
            return len(text)
        return write_once(text)

    class ChunkedFDWriter:
        def __init__(self, descriptor, *, closefd=True):
            self.descriptor = descriptor
            self.closefd = closefd

        def write(self, text):
            def write_once(part):
                data = memoryview(part.encode("utf-8"))
                while len(data):
                    written = real_write(self.descriptor, data)
                    data = data[written:]
                return len(part)

            return split_write(text, write_once)

        def flush(self):
            pass

        def fileno(self):
            return self.descriptor

        def __enter__(self):
            return self

        def close(self):
            if self.closefd:
                os.close(self.descriptor)

        def __exit__(self, exc_type, exc, traceback):
            self.close()
            return False

    class ChunkedIOWriter:
        def __init__(self, file, mode="r", *args, **kwargs):
            self.handle = real_io_open(file, mode, *args, **kwargs)

        def write(self, text):
            return split_write(text, self.handle.write, self.handle.flush)

        def flush(self):
            self.handle.flush()

        def fileno(self):
            return self.handle.fileno()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            self.handle.close()
            return False

    def chunked_io_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in ("w", "a", "+")):
            return ChunkedIOWriter(file, mode, *args, **kwargs)
        return real_io_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", lambda descriptor, *args, **kwargs: ChunkedFDWriter(descriptor, closefd=kwargs.get("closefd", True)))
    monkeypatch.setattr(io, "open", chunked_io_open)


def _read_iterations(path: Path) -> set[int]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) != 8:
        raise ValueError(f"saw {len(lines)} rows")
    return {json.loads(line)["iteration"] for line in lines}


def test_results_write_concurrent_readers_never_see_partial_rows(tmp_path, monkeypatch):
    out = _use_fast_output(tmp_path, monkeypatch)
    padding = "x" * 500
    assemble.write("cell", _rows(iteration=0, padding=padding))
    state = _ChunkedWriteState()
    _install_chunked_writer(monkeypatch, state)
    errors: list[BaseException] = []
    stop_reading = threading.Event()

    def writer():
        try:
            assemble.write("cell", _rows(iteration=1, padding=padding))
        except BaseException as exc:  # pragma: no cover - failure reporting
            errors.append(exc)

    def reader():
        while not stop_reading.is_set():
            try:
                if _read_iterations(out / "rows.jsonl") not in ({0}, {1}):
                    raise ValueError("mixed row generations")
            except PermissionError:
                if os.name != "nt":
                    raise
            except BaseException as exc:  # pragma: no cover - failure reporting
                errors.append(exc)
                return
            if os.name == "nt":
                time.sleep(0.001)

    write_thread = threading.Thread(target=writer)
    read_threads = [threading.Thread(target=reader) for _ in range(3)]
    for thread in read_threads:
        thread.start()
    write_thread.start()
    try:
        assert state.partial_written.wait(3), "writer never reached a partial write"
        assert _read_iterations(out / "rows.jsonl") == {0}
    finally:
        state.allow_rest.set()
        write_thread.join(timeout=5)
        stop_reading.set()
        for thread in read_threads:
            thread.join(timeout=5)

    assert not write_thread.is_alive()
    assert all(not thread.is_alive() for thread in read_threads)
    assert errors == []
    assert _read_iterations(out / "rows.jsonl") == {1}
    assert _temporary_files(out) == []


def test_results_write_retries_replace_permission_error(tmp_path, monkeypatch):
    import evals.harness.atomic_write as atomic_write

    out = _use_fast_output(tmp_path, monkeypatch)
    real_replace = atomic_write.os.replace
    real_fsync = atomic_write.os.fsync
    attempts = 0
    fsyncs = 0
    sleeps: list[float] = []

    def flaky_replace(source, destination):
        nonlocal attempts
        if Path(destination).name != "rows.jsonl":
            return real_replace(source, destination)
        attempts += 1
        if attempts < 3:
            raise PermissionError("reader still has the file open")
        return real_replace(source, destination)

    def spy_fsync(descriptor):
        nonlocal fsyncs
        fsyncs += 1
        return real_fsync(descriptor)

    monkeypatch.setattr(atomic_write.os, "replace", flaky_replace)
    monkeypatch.setattr(atomic_write.os, "fsync", spy_fsync)
    monkeypatch.setattr(atomic_write.time, "sleep", lambda seconds: sleeps.append(seconds))

    assemble.write("cell", _rows())

    assert attempts == 3
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0]
    assert fsyncs == 2
    assert _read_iterations(out / "rows.jsonl") == {0}
    assert _temporary_files(out) == []


def test_atomic_write_raises_after_replace_retries_and_cleans_temp(tmp_path, monkeypatch):
    import evals.harness.atomic_write as atomic_write

    target = tmp_path / "state.json"
    original = b'{"old": true}'
    target.write_bytes(original)
    attempts = 0

    def locked_replace(source, destination):
        nonlocal attempts
        attempts += 1
        raise PermissionError("reader still has the file open")

    monkeypatch.setattr(atomic_write.os, "replace", locked_replace)
    monkeypatch.setattr(atomic_write.time, "sleep", lambda seconds: None)

    with pytest.raises(PermissionError, match="reader still has the file open"):
        atomic_write.write_text_atomic(target, '{"new": true}')

    assert attempts == 5
    assert target.read_bytes() == original
    assert _temporary_files(tmp_path) == []


def test_atomic_write_round_trips_empty_unicode_and_huge_text(tmp_path):
    import evals.harness.atomic_write as atomic_write

    target = tmp_path / "state.txt"
    payloads = [
        "",
        "café schedule — 東京\n",
        json.dumps({"items": ["x" * 1000] * 100}, ensure_ascii=False),
    ]

    for content in payloads:
        atomic_write.write_text_atomic(target, content)
        assert target.read_text(encoding="utf-8") == content
    assert _temporary_files(tmp_path) == []


def test_interrupted_fd_adoption_closes_descriptor_and_preserves_target(tmp_path, monkeypatch):
    from evals.harness.atomic_write import write_text_atomic

    target = tmp_path / "state.json"
    target.write_bytes(b"old")
    descriptors = []
    error = KeyboardInterrupt("synthetic fd adoption interruption")

    def interrupt(descriptor, *args, **kwargs):
        descriptors.append(descriptor)
        raise error

    monkeypatch.setattr(os, "fdopen", interrupt)
    try:
        with pytest.raises(KeyboardInterrupt) as caught:
            write_text_atomic(target, "new")
        assert caught.value is error
        assert len(descriptors) == 1
        with pytest.raises(OSError):
            os.fstat(descriptors[0])
        assert target.read_bytes() == b"old"
        assert _temporary_files(tmp_path) == []
    finally:
        # The intentionally unfixed replay must not leave a process handle open.
        for descriptor in descriptors:
            try:
                os.close(descriptor)
            except OSError:
                pass


def test_failed_fd_adoption_does_not_replace_the_original_error(tmp_path, monkeypatch):
    from evals.harness.atomic_write import write_text_atomic

    target = tmp_path / "state.json"
    target.write_bytes(b"old")
    error = LookupError("synthetic wrapper setup failure")

    def consume_then_fail(descriptor, *args, closefd=True, **kwargs):
        if closefd:
            os.close(descriptor)
        raise error

    monkeypatch.setattr(os, "fdopen", consume_then_fail)
    with pytest.raises(LookupError) as caught:
        write_text_atomic(target, "new")
    assert caught.value is error
    assert target.read_bytes() == b"old"
    assert _temporary_files(tmp_path) == []


def test_interrupted_summary_write_preserves_summary_not_a_two_file_transaction(tmp_path, monkeypatch):
    out = _use_fast_output(tmp_path, monkeypatch)
    out.mkdir()
    summary = out / "summary.md"
    summary.write_bytes(b"earlier complete summary")
    (out / "rows.jsonl").write_bytes(b"earlier complete rows")
    original_writer = assemble.write_text_atomic

    def fail_summary(path, content):
        if path == summary:
            with monkeypatch.context() as fake:
                _install_partial_writer(fake)
                original_writer(path, content)
        else:
            original_writer(path, content)

    monkeypatch.setattr(assemble, "write_text_atomic", fail_summary)
    rows = _rows(iteration=7)
    with pytest.raises(OSError, match="simulated crash during write"):
        assemble.write("cell", rows)

    assert _read_iterations(out / "rows.jsonl") == {7}
    assert summary.read_bytes() == b"earlier complete summary"
    assert _temporary_files(out) == []


def test_wrapper_close_failure_does_not_mask_the_write_failure(tmp_path, monkeypatch):
    from evals.harness.atomic_write import write_text_atomic

    target = tmp_path / "state.json"
    target.write_bytes(b"old")
    primary = OSError("synthetic write error")

    class FailingWriter:
        def write(self, text):
            raise primary

        def close(self):
            raise OSError("synthetic wrapper close error")

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    monkeypatch.setattr(os, "fdopen", lambda *_args, **_kwargs: FailingWriter())
    with pytest.raises(OSError) as caught:
        write_text_atomic(target, "new")
    assert caught.value is primary
    assert target.read_bytes() == b"old"
    assert _temporary_files(tmp_path) == []
