"""Simple agent roster management - just a list of agent names."""

import json
import threading
import time
from pathlib import Path

from ...logging_config import logger
from ..tenancy import current_namespace, data_root, multi_tenant_enabled, scoped_data_dir

try:  # POSIX
    import fcntl
except ImportError:  # Windows has no fcntl
    fcntl = None
try:  # Windows
    import msvcrt
except ImportError:
    msvcrt = None


def _lock_file(handle) -> None:
    """Take a non-blocking exclusive lock; raise BlockingIOError if it is held."""
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    elif msvcrt is not None:
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise BlockingIOError(str(exc)) from exc


def _unlock_file(handle) -> None:
    if fcntl is not None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    elif msvcrt is not None:
        try:
            handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


class AgentRoster:
    """Simple roster that stores agent names in a JSON file."""

    def __init__(self, roster_path: Path):
        self._roster_path = roster_path
        self._agents: list[str] = []
        self.load()

    def load(self) -> None:
        """Load agent names from roster.json."""
        if self._roster_path.exists():
            try:
                with open(self._roster_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        self._agents = [str(name) for name in data]
            except Exception as exc:
                logger.warning(f"Failed to load roster.json: {exc}")
                self._agents = []
        else:
            self._agents = []
            self.save()

    def save(self) -> None:
        """Save agent names to roster.json with file locking."""
        max_retries = 5
        retry_delay = 0.1

        for attempt in range(max_retries):
            try:
                self._roster_path.parent.mkdir(parents=True, exist_ok=True)

                # Open file and acquire exclusive lock
                with open(self._roster_path, 'w', encoding='utf-8') as f:
                    _lock_file(f)
                    try:
                        json.dump(self._agents, f, indent=2)
                        return
                    finally:
                        _unlock_file(f)

            except BlockingIOError:
                # Lock is held by another process
                if attempt < max_retries - 1:
                    time.sleep(retry_delay)
                    retry_delay *= 2  # Exponential backoff
                else:
                    logger.warning("Failed to acquire lock on roster.json after retries")
            except Exception as exc:
                logger.warning(f"Failed to save roster.json: {exc}")
                break

    def add_agent(self, agent_name: str) -> None:
        """Add an agent to the roster if not already present."""
        if agent_name not in self._agents:
            self._agents.append(agent_name)
            self.save()

    def get_agents(self) -> list[str]:
        """Get list of all agent names."""
        return list(self._agents)

    def clear(self) -> None:
        """Clear the agent roster."""
        self._agents = []
        try:
            if self._roster_path.exists():
                self._roster_path.unlink()
            logger.info("Cleared agent roster")
        except Exception as exc:
            logger.warning(f"Failed to clear roster.json: {exc}")


def _roster_path() -> Path:
    return scoped_data_dir(data_root()) / "execution_agents" / "roster.json"

_agent_roster = None
_tenant_rosters = {}
_roster_lock = threading.Lock()


def get_agent_roster() -> AgentRoster:
    """Get the current tenant roster (or the single-user roster when the flag is off)."""
    global _agent_roster
    with _roster_lock:
        if multi_tenant_enabled():
            namespace = current_namespace()
            if namespace not in _tenant_rosters:
                _tenant_rosters[namespace] = AgentRoster(_roster_path())
            return _tenant_rosters[namespace]
        if _agent_roster is None:
            _agent_roster = AgentRoster(_roster_path())
        return _agent_roster
