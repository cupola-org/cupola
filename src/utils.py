from __future__ import annotations

import re
from pathlib import Path


def safe_name(value: str | None, fallback: str = "unknown") -> str:
	raw = (value or fallback).strip() or fallback
	return re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._").lower() or fallback


def process_start(pid: int) -> int | None:
	"""Returns when the process started, in clock ticks after boot, from /proc.

	A pid can be reused after its process ends, so the start time tells the two apart. Returns None
	when the process is gone or has exited and waits to be reaped, and on a system without /proc.
	"""
	try:
		stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
	except OSError:
		return None
	# The command name in parentheses may hold spaces, so the fields are counted after it.
	fields = stat.rpartition(")")[2].split()
	return None if fields[0] == "Z" else int(fields[19])
