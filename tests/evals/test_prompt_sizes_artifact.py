import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_SOURCE_SUFFIXES = {".py", ".md"}
_EXTRA_FILES = {Path("evals/setups/upstream/tools.json")}
_EXCLUDED_DIRS = {"__pycache__", "data", "results", "runs"}


def _copy_harness_sources(destination: Path) -> None:
    for tree in ("evals", "server"):
        for source in (ROOT / tree).rglob("*"):
            relative = source.relative_to(ROOT)
            if source.is_dir() or any(part in _EXCLUDED_DIRS for part in relative.parts):
                continue
            if source.suffix not in _SOURCE_SUFFIXES and relative not in _EXTRA_FILES:
                continue
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    (destination / "evals" / "results").mkdir(exist_ok=True)


def _native_text_bytes(committed: bytes, *, line_ending: bytes) -> bytes:
    # The existing generator writes in text mode with the platform's newline.
    # Normalize only checkout line endings; preserve every other byte.
    return committed.replace(b"\r\n", b"\n").replace(b"\n", line_ending)


def test_artifact_comparison_translates_only_checkout_line_endings():
    lf = b'{\n  "key": 42\n}'
    crlf = b'{\r\n  "key": 42\r\n}'
    assert _native_text_bytes(lf, line_ending=b"\r\n") == crlf
    assert _native_text_bytes(crlf, line_ending=b"\n") == lf
    assert _native_text_bytes(crlf, line_ending=b"\r\n") == crlf


def test_committed_prompt_sizes_artifact_reproduces_byte_for_byte(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _copy_harness_sources(checkout)
    committed = ROOT / "evals" / "results" / "prompt_sizes.json"
    before = committed.read_bytes()

    env = {"TEMP": str(tmp_path / "temp"), "PYTHONIOENCODING": "utf-8"}
    for key in ("PATH", "SYSTEMROOT"):
        if key in os.environ:
            env[key] = os.environ[key]
    result = subprocess.run(
        [sys.executable, "-m", "evals.harness.prompt_sizes"],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    generated = checkout / "evals" / "results" / "prompt_sizes.json"
    payload = json.loads(generated.read_text(encoding="utf-8"))
    expected_keys = {
        f"{setup}|{size}"
        for setup in ("b0", "b1", "b2-lexical", "ours")
        for size in (30, 200, 1000, 5000, 20000)
    }
    assert set(payload) == expected_keys
    assert all(type(value) is int and value > 0 for value in payload.values())
    assert payload["b0|20000"] > payload["b0|30"]
    assert generated.read_bytes() == _native_text_bytes(before, line_ending=os.linesep.encode("ascii"))
    assert committed.read_bytes() == before
