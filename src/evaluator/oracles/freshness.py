"""Checks that an output file was written during the agent's run.

A repository can commit the outputs an oracle compares with its references, and then a comparison
alone passes before the agent runs anything. These checks compare the file's modification time with
the time the agent started. A touch of the file also moves its modification time, so a check on the
commands the agent ran is needed to tell a rewrite from a touch.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime

from constants import DEFAULT_ORACLE_CHECK_TIMEOUT
from models import OracleInput

from .oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from .reporting import BaseCheck, CheckResult


def run_start(context: OracleInput) -> datetime | None:
	"""Returns when the agent started, or None when the oracle scores no run.

	The runner records the start in runtime_result.started_at, and a rescore reads it back from the
	saved run.
	"""
	result = context.runtime_result
	return None if result is None else result.started_at


def read_mtime(path: OraclePath, executor: RuntimeCheckExecutor) -> int:
	"""Returns the file's modification time in whole seconds since the epoch.

	The time is read with GNU stat in the target, so it comes from the clock of the machine that
	wrote the file.

	Raises:
		OSError: The file is missing or stat fails.
	"""
	resolved = str(executor.resolve_path(path))
	result = executor.run_process_capture(
		cmd=("stat", "-c", "%Y", "--", resolved),
		cwd=None,
		env=None,
		timeout_seconds=DEFAULT_ORACLE_CHECK_TIMEOUT,
	)
	output = result.stdout.strip()
	if result.returncode != 0 or not output.isdigit():
		detail = result.stderr.strip() or f"rc={result.returncode}"
		raise OSError(f"cannot read the modification time of {resolved}: {detail}")
	return int(output)


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class WrittenDuringRunCheck(BaseCheck):
	"""Requires that a file was modified at or after the agent started.

	The modification time has whole seconds, so a file written in the second the agent started
	passes. Without a run start the check fails, since nothing shows the file came from a run.
	"""

	label: str
	path: OraclePath
	started_at: datetime | None

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Compares the file's modification time with the run start."""
		if self.started_at is None:
			return CheckResult.failure(
				f"{self.label}: no run start is known, so the file cannot be shown to come from a run"
			)
		try:
			mtime = read_mtime(self.path, executor)
		except OSError as exc:
			return CheckResult.failure(f"{self.label}: {exc}")
		start = int(self.started_at.timestamp())
		if mtime < start:
			return CheckResult.failure(
				f"{self.label}: last modified at {mtime}, before the run started at {start}"
			)
		return CheckResult.success(f"{self.label}: written during the run")
