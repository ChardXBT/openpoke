"""The frozen quality eval stays frozen and reproduces its committed baseline."""

import json
from pathlib import Path

from evals.frozen.run import ROOT, cases_hash, summarize

BASELINE = ROOT / "baseline" / "summary.json"


def test_frozen_cases_hash_matches():
    expected = (ROOT / "cases.sha256").read_text(encoding="utf-8").split()[0]
    assert cases_hash() == expected


def test_frozen_eval_reproduces_committed_baseline(tmp_path):
    cases = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    current = summarize(cases, tmp_path)
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert current == baseline
    assert (current["passed"], current["total"], current["pass_rate"]) == (7, 7, 1.0)


def test_frozen_summary_json_round_trips_exact_baseline_bytes(tmp_path):
    from evals.frozen.run import main
    from tests.evals.atomic_write_simulation import temporary_files

    assert main(["--out", str(tmp_path)]) == 0

    written = (tmp_path / "summary.json").read_bytes()
    assert written == BASELINE.read_bytes()
    assert "Zoë".encode("utf-8") in written
    assert temporary_files(tmp_path) == []


def test_frozen_summary_mid_write_crash_preserves_previous_file(tmp_path, monkeypatch):
    import pytest

    from evals.frozen.run import main
    from tests.evals.atomic_write_simulation import install_partial_write_crash, temporary_files

    target = tmp_path / "summary.json"
    original = b'{"old": "summary"}\n'
    target.write_bytes(original)
    install_partial_write_crash(monkeypatch, target)

    with pytest.raises(OSError, match="simulated crash during write"):
        main(["--out", str(tmp_path)])

    assert target.read_bytes() == original
    assert temporary_files(tmp_path) == []
