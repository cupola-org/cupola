from __future__ import annotations

from dataclasses import dataclass

from evaluator.oracles.oracle_checks_runtime import (
	RuntimeCheckExecutor,
	RuntimePath,
	check_read_file_text,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult


def _status_lines(text: str) -> list[str]:
	"""Return the non-empty, stripped lines of a <bench>.hash file, the validate.sh output."""
	return [line.strip() for line in text.splitlines() if line.strip()]


def _read_text(path: RuntimePath, executor: RuntimeCheckExecutor) -> str:
	"""Reads a saved result file from the workspace through the phase executor.

	Benchmark output may hold bytes that are not UTF-8. Such a file is read again as Latin-1, which
	keeps the ASCII status lines and markers the checks look for.
	"""
	try:
		return check_read_file_text(path, executor=executor)
	except UnicodeDecodeError:
		return check_read_file_text(path, encoding="latin-1", executor=executor)


@dataclass(frozen=True, slots=True, kw_only=True)
class KoalaCorrectnessCheck(BaseCheck):
	"""Validate a benchmark's saved <bench>.hash, the validate.sh output.

	This follows the correct function in Koala's main.sh. The run is correct only if every status
	line ends in the token 0. It also requires the expected number of status lines, so no script was
	silently skipped on --min.
	"""

	path: RuntimePath
	expected_lines: int

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		file_name = self.path.value.name
		try:
			text = _read_text(self.path, executor)
		except OSError as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		lines = _status_lines(text)
		if not lines:
			return CheckResult.failure(f"{file_name} is empty (no validation status lines)")

		bad: list[str] = []
		for line in lines:
			status = line.split()[-1]
			if status != "0":
				bad.append(line)

		if bad:
			return CheckResult.failure(
				f"{file_name}: {len(bad)} of {len(lines)} status line(s) not 0 "
				f"(e.g. {bad[0]!r}) — benchmark did not pass validation"
			)

		if len(lines) != self.expected_lines:
			return CheckResult.failure(
				f"{file_name}: got {len(lines)} status line(s), expected "
				f"{self.expected_lines} — wrong number of scripts validated"
			)

		return CheckResult.success(
			message=(
				f"{file_name}: {len(lines)}/{self.expected_lines} scripts validated (all status 0)"
			)
		)


@dataclass(frozen=True, slots=True, kw_only=True)
class KoalaPassLogCheck(BaseCheck):
	"""Pass only if the harness log shows <bench> [pass] and never <bench> [fail]."""

	path: RuntimePath
	bench: str

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		file_name = self.path.value.name
		try:
			text = _read_text(self.path, executor)
		except OSError as exc:
			return CheckResult.failure(f"failed to read {self.path}: {exc}")

		fail_marker = f"{self.bench} [fail]"
		pass_marker = f"{self.bench} [pass]"
		if fail_marker in text:
			return CheckResult.failure(f"{file_name} reports {fail_marker!r}")
		if pass_marker not in text:
			return CheckResult.failure(
				f"{file_name} does not contain {pass_marker!r} (harness verdict missing)"
			)
		return CheckResult.success(message=f"{file_name} reports {pass_marker!r}")
