import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _copy_harness_sources(destination: Path) -> None:
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "results")
    shutil.copytree(ROOT / "evals", destination / "evals", ignore=ignore)
    shutil.copytree(ROOT / "server", destination / "server", ignore=ignore)
    (destination / "evals" / "results").mkdir()


def test_committed_prompt_sizes_artifact_reproduces_byte_for_byte(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _copy_harness_sources(checkout)
    committed = ROOT / "evals" / "results" / "prompt_sizes.json"
    before = committed.read_bytes()

    env = os.environ.copy()
    env["TEMP"] = str(tmp_path / "temp")
    result = subprocess.run(
        [sys.executable, "-m", "evals.harness.prompt_sizes"],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    generated = checkout / "evals" / "results" / "prompt_sizes.json"
    assert generated.read_bytes() == before
    assert committed.read_bytes() == before
