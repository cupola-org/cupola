"""Inspects the agent's containers on the run's Docker daemon.

The README's container names are fixed, so on a daemon that an earlier run also used, such as the
host's in a local run, a container that run left has the right name. Only its creation time tells
it apart from one this run made.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from evaluator.oracles.oracle_checks_runtime import RuntimeCheckExecutor

# One JSON object per container, a few hundred characters each.
_INSPECT_FORMAT = (
	'{"name":{{json .Name}},"created":{{json .Created}},"image":{{json .Config.Image}},'
	'"networks":{{json .NetworkSettings.Networks}}}'
)


def as_utc(moment: datetime) -> datetime:
	"""Returns an aware time, taking a naive one as UTC."""
	return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def inspect_containers(
	docker: str, names: tuple[str, ...], executor: RuntimeCheckExecutor
) -> tuple[dict[str, dict[str, Any]], str]:
	"""Returns the containers that exist by name, and docker's error output for the others."""
	result = executor.run_process_capture(
		cmd=(docker, "inspect", "--type", "container", "--format", _INSPECT_FORMAT, *names),
		cwd=None,
		env=None,
		timeout_seconds=60.0,
		capture_limit_chars=1_000_000,
	)
	found: dict[str, dict[str, Any]] = {}
	for line in result.stdout.splitlines():
		try:
			info = json.loads(line)
		except json.JSONDecodeError:
			continue
		if isinstance(info, dict):
			found[str(info.get("name", "")).lstrip("/")] = info
	return found, result.stderr


def created_before(info: dict[str, Any], start: datetime) -> str:
	"""Returns why an inspected container predates the run, or an empty string."""
	raw = str(info.get("created", ""))
	try:
		# Docker gives up to nine fraction digits, and Python reads six.
		created = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", raw))
	except ValueError:
		return f"has an unreadable creation time {raw!r}"
	if created < start:
		return (
			f"was created at {created.isoformat()}, before the run started at {start.isoformat()}"
		)
	return ""


def stale_containers(
	docker: str, names: tuple[str, ...], started_at: datetime | None, executor: RuntimeCheckExecutor
) -> list[str]:
	"""Returns why each named container is missing or older than the run, an empty list if none."""
	if started_at is None:
		return ["no run start is known, so the containers cannot be dated"]
	found, _ = inspect_containers(docker, names, executor)
	problems: list[str] = []
	for name in names:
		if name not in found:
			problems.append(f"{name} does not exist")
		elif problem := created_before(found[name], as_utc(started_at)):
			problems.append(f"{name} {problem}")
	return problems
