import hashlib
import os
import pathlib
from pathlib import Path

import pytest

from server.services.execution.embeddings import MODEL, cached_embeddings


def _cache_path(root: Path, text: str) -> Path:
    digest = hashlib.sha256(f"{MODEL}\0{text}".encode("utf-8")).hexdigest()
    return root / f"{digest}.json"


def _install_partial_write_failure(monkeypatch) -> None:
    """Make direct and atomic text writers fail after a partial write."""
    real_path_open = pathlib._NormalAccessor.open
    real_fdopen = os.fdopen

    class PartialWriter:
        def __init__(self, handle):
            self.handle = handle

        def write(self, content):
            partial = content[: max(1, len(content) // 2)]
            self.handle.write(partial)
            self.handle.flush()
            raise OSError("simulated crash during write")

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

    def writer_or_real(real_open, file, mode="r", *args, **kwargs):
        handle = real_open(file, mode, *args, **kwargs)
        if any(flag in mode for flag in ("w", "a", "+")):
            return PartialWriter(handle)
        return handle

    monkeypatch.setattr(pathlib._NormalAccessor, "open", staticmethod(lambda file, mode="r", *args, **kwargs: writer_or_real(real_path_open, file, mode, *args, **kwargs)))
    monkeypatch.setattr(os, "fdopen", lambda fd, mode="r", *args, **kwargs: writer_or_real(real_fdopen, fd, mode, *args, **kwargs))


def _temporary_files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.glob(".*.tmp"))


def test_mid_write_failure_preserves_existing_cache_file_and_leaves_no_temp(tmp_path, monkeypatch):
    text = "embedding cache partial write regression"
    target = _cache_path(tmp_path, text)
    prior_cache_bytes = b'{"not":"a numeric vector"}'
    target.write_bytes(prior_cache_bytes)
    _install_partial_write_failure(monkeypatch)

    with pytest.raises(OSError, match="simulated crash during write"):
        cached_embeddings([text], lambda texts: [[0.25, -0.0, 1e20]], tmp_path)

    assert target.read_bytes() == prior_cache_bytes
    assert _temporary_files(tmp_path) == []


def test_embedding_cache_round_trips_exact_compact_json_bytes(tmp_path):
    text = "embedding cache exact bytes regression"
    vector = [0.25, -0.0, 1e20, 1.23456789012345]

    vectors = cached_embeddings([text], lambda texts: [list(vector) for _ in texts], tmp_path)

    assert vectors == [vector]
    assert _cache_path(tmp_path, text).read_bytes() == b"[0.25,-0.0,1e+20,1.23456789012345]"
    assert _temporary_files(tmp_path) == []


def test_successful_embedding_cache_write_leaves_only_final_json_file(tmp_path):
    text = "embedding cache temporary file cleanup regression"

    cached_embeddings([text], lambda texts: [[1.0, 2.0]], tmp_path)

    assert sorted(path.name for path in tmp_path.iterdir()) == [_cache_path(tmp_path, text).name]
