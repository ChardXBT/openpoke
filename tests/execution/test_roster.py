import builtins
import json

from server.services.execution.roster import AgentRoster


def test_roster_uses_utf8_with_non_utf8_platform_default(monkeypatch, tmp_path):
    real_open = builtins.open
    seen_encodings = []

    def open_with_cp1252_default(file, mode="r", buffering=-1, encoding=None, errors=None,
                                 newline=None, closefd=True, opener=None):
        if "b" in mode:
            return real_open(file, mode, buffering=buffering, closefd=closefd, opener=opener)
        seen_encodings.append(encoding)
        if encoding is None:
            encoding = "cp1252"
        return real_open(file, mode, buffering=buffering, encoding=encoding, errors=errors,
                         newline=newline, closefd=closefd, opener=opener)

    monkeypatch.setattr(builtins, "open", open_with_cp1252_default)

    roster_path = tmp_path / "roster.json"
    roster_path.write_bytes(json.dumps(["existing é"], ensure_ascii=False).encode("utf-8"))

    roster = AgentRoster(roster_path)
    assert roster.get_agents() == ["existing é"]

    roster.add_agent("new 🍣 agent")
    reloaded = AgentRoster(roster_path)
    assert reloaded.get_agents() == ["existing é", "new 🍣 agent"]
    assert len(seen_encodings) >= 2
    assert seen_encodings == ["utf-8"] * len(seen_encodings)
