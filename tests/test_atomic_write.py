import io
import json
import os
import time
import threading
from pathlib import Path

import pytest


def _atomic_module():
    import server.services.atomic_write as atomic_write

    return atomic_write


def _install_partial_writer(monkeypatch) -> None:
    """Make either the direct or atomic writer fail after a partial write."""
    real_io_open = io.open
    real_write = os.write

    class PartialFDWriter:
        def __init__(self, descriptor):
            self.descriptor = descriptor

        def write(self, text):
            real_write(self.descriptor, text.encode("utf-8")[:9])
            raise OSError("simulated crash during write")

        def flush(self):
            pass

        def fileno(self):
            return self.descriptor

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            os.close(self.descriptor)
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

    monkeypatch.setattr(os, "fdopen", lambda descriptor, *args, **kwargs: PartialFDWriter(descriptor))
    monkeypatch.setattr(io, "open", partial_io_open)


def _temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))


def test_atomic_write_failure_preserves_old_file_and_cleans_temp(tmp_path, monkeypatch):
    atomic_write = _atomic_module()
    target = tmp_path / "state.json"
    original = b'{"old": true}'
    target.write_bytes(original)
    _install_partial_writer(monkeypatch)

    with pytest.raises(OSError, match="simulated crash during write"):
        atomic_write.write_text_atomic(target, '{"new": true}')

    assert target.read_bytes() == original
    assert _temporary_files(tmp_path) == []


def test_atomic_write_round_trips_empty_unicode_and_huge_text(tmp_path):
    atomic_write = _atomic_module()
    target = tmp_path / "state.json"
    payloads = [
        "",
        "café schedule — 東京\n",
        json.dumps({"items": ["x" * 1000] * 100}, ensure_ascii=False),
    ]

    for content in payloads:
        atomic_write.write_text_atomic(target, content)
        assert target.read_text(encoding="utf-8") == content
    assert _temporary_files(tmp_path) == []


def test_atomic_write_concurrent_readers_never_see_partial_json(tmp_path):
    atomic_write = _atomic_module()
    target = tmp_path / "state.json"
    width = 2000
    errors: list[BaseException] = []
    stop = threading.Event()
    atomic_write.write_text_atomic(target, json.dumps([0] * width))

    def writer() -> None:
        try:
            for iteration in range(1, 41):
                atomic_write.write_text_atomic(target, json.dumps([iteration] * width))
        except BaseException as exc:  # pragma: no cover - failure reporting
            errors.append(exc)
        finally:
            stop.set()

    def reader() -> None:
        while not stop.is_set():
            try:
                values = json.loads(target.read_text(encoding="utf-8"))
                assert len(values) == width
                assert len(set(values)) == 1
            except PermissionError:
                if os.name != "nt":
                    raise
            except BaseException as exc:  # pragma: no cover - failure reporting
                errors.append(exc)
                return
            if os.name == "nt":
                time.sleep(0.001)

    write_thread = threading.Thread(target=writer)
    readers = [threading.Thread(target=reader) for _ in range(3)]
    for thread in readers:
        thread.start()
    write_thread.start()
    write_thread.join(timeout=10)
    stop.set()
    for thread in readers:
        thread.join(timeout=10)

    assert not write_thread.is_alive()
    assert all(not thread.is_alive() for thread in readers)
    assert errors == []
    assert _temporary_files(tmp_path) == []


def test_atomic_write_retries_replace_permission_error(tmp_path, monkeypatch):
    atomic_write = _atomic_module()
    target = tmp_path / "state.json"
    target.write_text('{"old": true}', encoding="utf-8")
    real_replace = atomic_write.os.replace
    real_fsync = atomic_write.os.fsync
    attempts = 0
    sleeps: list[float] = []
    fsyncs = 0

    def flaky_replace(source, destination):
        nonlocal attempts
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

    atomic_write.write_text_atomic(target, '{"new": true}')

    assert attempts == 3
    assert len(sleeps) == 2
    assert fsyncs == 1
    assert target.read_text(encoding="utf-8") == '{"new": true}'
    assert _temporary_files(tmp_path) == []


def test_atomic_write_raises_after_replace_retries_and_cleans_temp(tmp_path, monkeypatch):
    atomic_write = _atomic_module()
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


def test_demo_mailbox_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    from server.services.gmail.demo_mailbox import DemoMailbox

    path = tmp_path / "box.json"
    box = DemoMailbox(path)
    original = path.read_bytes()
    _install_partial_writer(monkeypatch)

    with pytest.raises(OSError, match="simulated crash during write"):
        box.inject("Alice <alice@example.test>", "atomicity", "new state")

    assert path.read_bytes() == original
    assert _temporary_files(tmp_path) == []


def test_demo_mailbox_write_round_trips_and_preserves_json_format(tmp_path):
    from server.services.gmail.demo_mailbox import DemoMailbox

    path = tmp_path / "box.json"
    box = DemoMailbox(path)
    assert path.read_bytes() == json.dumps(box._state, indent=1).encode("utf-8")
    box.inject("Café Sender <cafe@example.test>", "_unicode_東京", "body with unicode —")
    assert DemoMailbox(path).messages() == box.messages()
    assert _temporary_files(tmp_path) == []


def test_seen_store_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    from server.services.gmail.seen_store import GmailSeenStore

    path = tmp_path / "seen.json"
    original = b'["old-message"]'
    path.write_bytes(original)
    store = GmailSeenStore(path)
    _install_partial_writer(monkeypatch)

    store.mark_seen(["new-message"])

    assert path.read_bytes() == original
    assert _temporary_files(tmp_path) == []


def test_seen_store_write_round_trips_and_preserves_json_format(tmp_path):
    from server.services.gmail.seen_store import GmailSeenStore

    path = tmp_path / "seen.json"
    store = GmailSeenStore(path)
    store.mark_seen(["", None, "café-東京", "duplicate", "duplicate"])

    expected = ["café-東京", "duplicate"]
    assert store.snapshot() == expected
    assert path.read_bytes() == json.dumps(expected).encode("utf-8")
    assert GmailSeenStore(path).snapshot() == expected
    assert _temporary_files(tmp_path) == []
