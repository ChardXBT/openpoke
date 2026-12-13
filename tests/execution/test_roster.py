import os
import subprocess
import sys
from pathlib import Path


def test_roster_utf8_round_trip_with_non_utf8_platform_default(tmp_path):
    roster_path = tmp_path / "roster.json"
    script = r'''
import json
import sys
import warnings
from pathlib import Path

from server.services.execution.roster import AgentRoster

# Detect an implicit encoding even where the platform default is UTF-8,
# and even though json.dump escapes non-ASCII content on write.
warnings.filterwarnings(
    "error", category=EncodingWarning, module=r"^server\.services\.execution\.roster$"
)
path = Path(sys.argv[1])
path.write_bytes(json.dumps(["existing \u00e9"], ensure_ascii=False).encode("utf-8"))

roster = AgentRoster(path)
assert roster.get_agents() == ["existing \u00e9"], roster.get_agents()

roster.add_agent("new \U0001f363 agent")
reloaded = AgentRoster(path)
assert reloaded.get_agents() == ["existing \u00e9", "new \U0001f363 agent"], reloaded.get_agents()
'''
    env = os.environ.copy()
    env["PYTHONUTF8"] = "0"
    env["LC_ALL"] = "C"
    env.pop("PYTHONIOENCODING", None)

    result = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-X", "warn_default_encoding",
         "-c", script, str(roster_path)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        timeout=30,
        text=True,
        encoding="utf-8",
    )

    assert result.returncode == 0, result.stderr
