"""Checks that outputs come from the agent's run.

A repository can commit or ship the outputs an oracle checks, and then the check passes before the
agent runs anything. WrittenDuringRunCheck compares a file's modification time with the time the
agent started. A touch of the file also moves its modification time, so a check on the commands the
agent ran is needed to tell a rewrite from a touch. NoShippedCopiesCheck compares outputs with the
checksums of the copies the artifact ships.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import datetime

from constants import DEFAULT_ORACLE_CHECK_TIMEOUT
from models import OracleInput

from .oracle_checks_runtime import OraclePath, RuntimeCheckExecutor
from .reporting import BaseCheck, CheckResult

# Enough to hash a few hundred result files and figures.
_HASH_TIMEOUT_SECONDS = 120.0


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


def read_sha256(
	root: OraclePath, rel_paths: Sequence[str], executor: RuntimeCheckExecutor
) -> dict[str, str]:
	"""Returns the SHA-256 of each of rel_paths under root that exists, keyed by its path.

	The checksums come from sha256sum in the target. A missing file is left out.

	Raises:
		OSError: sha256sum timed out.
	"""
	if not rel_paths or not executor.path_is_dir(root):
		return {}
	result = executor.run_process_capture(
		cmd=("sha256sum", "--", *rel_paths),
		cwd=root,
		env=None,
		timeout_seconds=_HASH_TIMEOUT_SECONDS,
		# Room for every output line, a checksum, two spaces, the path and a newline.
		capture_limit_chars=sum(len(rel) + 68 for rel in rel_paths),
	)
	if result.timed_out:
		raise OSError(f"sha256sum timed out after {_HASH_TIMEOUT_SECONDS} seconds in {root}")
	wanted = set(rel_paths)
	digests: dict[str, str] = {}
	for line in result.stdout.splitlines():
		digest, _, name = line.partition("  ")
		if len(digest) == 64 and name in wanted:
			digests[name] = digest
	return digests


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class NoShippedCopiesCheck(BaseCheck):
	"""Fails when an output is byte for byte the copy the artifact ships.

	Some artifacts ship the results or figures their scripts produce, so a copy of them would pass a
	check of the output's format. A missing output passes, since other checks require it.

	Attributes:
		root: The directory the shipped paths are relative to.
		shipped: The SHA-256 of each shipped file, keyed by its path under root.
	"""

	root: OraclePath
	shipped: Mapping[str, str]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Hashes the outputs at the shipped paths and compares them with the shipped files."""
		try:
			digests = read_sha256(self.root, sorted(self.shipped), executor)
		except OSError as exc:
			return CheckResult.failure(str(exc))
		copies = sorted(rel for rel, digest in digests.items() if digest == self.shipped[rel])
		if copies:
			listed = ", ".join(copies[:8]) + (", ..." if len(copies) > 8 else "")
			return CheckResult.failure(
				f"{len(copies)} output(s) equal the copies the artifact ships, {listed}"
			)
		return CheckResult.success(
			f"none of the {len(digests)} outputs found equals a shipped copy"
		)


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
