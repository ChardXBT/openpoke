"""Test helpers that simulate a process crash during a file write."""

from __future__ import annotations

import io
import os
from pathlib import Path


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
    real_io_open = io.open
    real_fdopen = os.fdopen
    real_write_text = Path.write_text

    def partial_write_text(self, data, *args, **kwargs):
        if Path(self) == Path(target):
            real_write_text(self, data[:9], *args, **kwargs)
            raise OSError("simulated crash during write")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", partial_write_text)

    def is_write(args, kwargs) -> bool:
        mode = kwargs.get("mode", args[1] if len(args) > 1 else "r")
        return any(flag in mode for flag in ("w", "a", "x", "+"))

    def wrap(opener):
        def open_maybe_partial(*args, **kwargs):
            handle = opener(*args, **kwargs)
            if is_write(args, kwargs):
                return PartialWriter(handle)
            return handle

        return open_maybe_partial

    monkeypatch.setattr(io, "open", wrap(real_io_open))
    monkeypatch.setattr(os, "fdopen", wrap(real_fdopen))


def temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))
