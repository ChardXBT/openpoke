"""Atomic file writes for eval state files."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

_REPLACE_ATTEMPTS = 5
_REPLACE_RETRY_DELAY = 0.05


def write_text_atomic(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    """Write text so readers only see the old or the new complete file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        # Retain ownership of the raw descriptor until the text wrapper is
        # finished. A failed or interrupted wrapper setup cannot steal it.
        try:
            handle = os.fdopen(descriptor, "w", encoding=encoding, newline="", closefd=False)
            try:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                # Buffered close may try to flush again. Do not mask the first error.
                try:
                    handle.close()
                except OSError:
                    pass
                raise
            else:
                handle.close()
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            raise
        else:
            # Windows replacement requires our own raw handle to be closed.
            os.close(descriptor)

        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(_REPLACE_RETRY_DELAY * (attempt + 1))
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
