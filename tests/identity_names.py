"""The project's names, which nothing that reaches the agent may contain."""

from __future__ import annotations

IDENTIFYING_NAMES = ("aebench", "cupola", "artevalbench")


def identifying_names_in(text: str) -> list[str]:
	"""The project's names that text contains, ignoring case."""
	lowered = text.lower()
	return [name for name in IDENTIFYING_NAMES if name in lowered]
