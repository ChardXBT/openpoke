"""Offline keyword baseline for the labelled importance set.

This is not the production LLM classifier. It exists so the labelled set can be
scored without keys or network access.
"""

from __future__ import annotations

_IMPORTANT_MARKERS = (
    "one-time code",
    "login code",
    "interview",
    "cancelled",
    "overdue",
    "schedule change",
    "delayed",
    "rebook",
    "confirm the new time",
)


def keyword_important(subject: str, body: str) -> bool:
    text = f"{subject} {body}".casefold()
    return any(marker in text for marker in _IMPORTANT_MARKERS)
