"""Oracle check results, report generation, and report logging."""

from __future__ import annotations

import abc
import dataclasses
import enum
import logging
import pathlib
from collections.abc import Callable, Sequence
from typing import Protocol, runtime_checkable

from .oracle_checks_runtime import RuntimeCheckExecutor, UnusableImageError


class CheckOutcome(enum.Enum):
	"""Final status of one oracle check in a report."""

	PASSED = "passed"
	FAILED = "failed"
	WARNING = "warning"


@dataclasses.dataclass(frozen=True, slots=True)
class CheckResult:
	"""Detailed result returned by a check.

	Attributes:
		ok: Whether the check met its requirement.
		message: Short summary for people.
		stdout: Captured standard output, when there is a process.
		stderr: Captured standard error, when there is a process.
		returncode: Exit code of the process, when there is one.
		timed_out: Whether the process ran past its timeout.
		cwd: Working directory of the process.
	"""

	ok: bool
	message: str
	stdout: str = ""
	stderr: str = ""
	returncode: int | None = None
	timed_out: bool = False
	cwd: pathlib.Path | None = None

	@classmethod
	def success(
		cls,
		message: str = "",
		*,
		stdout: str = "",
		stderr: str = "",
		returncode: int | None = None,
		timed_out: bool = False,
		cwd: pathlib.Path | None = None,
	) -> CheckResult:
		"""Creates a successful check result."""
		return cls(
			ok=True,
			message=message,
			stdout=stdout,
			stderr=stderr,
			returncode=returncode,
			timed_out=timed_out,
			cwd=cwd,
		)

	@classmethod
	def failure(
		cls,
		message: str,
		*,
		stdout: str = "",
		stderr: str = "",
		returncode: int | None = None,
		timed_out: bool = False,
		cwd: pathlib.Path | None = None,
	) -> CheckResult:
		"""Creates a failed check result."""
		return cls(
			ok=False,
			message=message,
			stdout=stdout,
			stderr=stderr,
			returncode=returncode,
			timed_out=timed_out,
			cwd=cwd,
		)


@runtime_checkable
class Checkable(Protocol):
	"""The interface every oracle check implements."""

	@property
	def name(self) -> str:
		"""Returns the check name used in reports."""
		raise NotImplementedError

	@property
	def optional(self) -> bool:
		"""Returns whether failure should be reported as a warning."""
		raise NotImplementedError

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Evaluates the check and returns its detailed result."""
		raise NotImplementedError


@dataclasses.dataclass(frozen=True, slots=True)
class CheckEntry:
	"""Short report entry for one evaluated check.

	Attributes:
		name: Check name shown in logs and reports.
		outcome: Final status, after optional checks are taken into account.
		message: Short summary for people.
		optional: Whether the check only informs and is not required.
	"""

	name: str
	outcome: CheckOutcome
	message: str
	optional: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class OracleReport:
	"""Immutable collection of evaluated oracle checks."""

	results: tuple[CheckEntry, ...]

	@property
	def ok(self) -> bool:
		"""Returns whether no required check failed."""
		return all(
			entry.outcome != CheckOutcome.FAILED for entry in self.results if not entry.optional
		)

	@property
	def passed_count(self) -> int:
		"""Returns the number of successful checks."""
		return sum(1 for entry in self.results if entry.outcome == CheckOutcome.PASSED)

	@property
	def failed_count(self) -> int:
		"""Returns the number of required checks that failed."""
		return sum(1 for entry in self.results if entry.outcome == CheckOutcome.FAILED)


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class BaseCheck(Checkable, abc.ABC):
	"""Base class for named oracle checks that may be optional."""

	name: str
	optional: bool = False

	@abc.abstractmethod
	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Evaluates the check."""
		raise NotImplementedError


@dataclasses.dataclass(frozen=True, slots=True, kw_only=True)
class Check(BaseCheck):
	"""Adapts a callable into a check object."""

	fn: Callable[[RuntimeCheckExecutor], CheckResult]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Evaluates the wrapped callable."""
		return self.fn(executor)


def run_checks(
	checks: Sequence[Checkable],
	*,
	logger: logging.Logger,
	executor: RuntimeCheckExecutor,
) -> OracleReport:
	"""Evaluates checks and turns their results into a report.

	Each check runs on its own. An unexpected exception fails the current check, or warns for an
	optional check, and the remaining checks still run.

	Args:
		checks: Checks to evaluate, in order.
		logger: Receives unexpected check exceptions.
		executor: Phase executor given to every check.

	Returns:
		A report with one entry per check.
	"""
	results: list[CheckEntry] = []

	for check in checks:
		try:
			result = check.check(executor)
			if result.ok:
				outcome = CheckOutcome.PASSED
				message = result.message or "ok"
			else:
				outcome = CheckOutcome.WARNING if check.optional else CheckOutcome.FAILED
				message = result.message or "failed"
		except UnusableImageError as exc:
			outcome = CheckOutcome.WARNING if check.optional else CheckOutcome.FAILED
			message = str(exc)
		except Exception as exc:
			# Keep the phase going, and record a coding error as a failure of the check that raised
			# it.
			outcome = CheckOutcome.WARNING if check.optional else CheckOutcome.FAILED
			message = f"unexpected error: {type(exc).__name__}: {exc}"
			logger.exception(
				"check %r raised an unexpected exception",
				check.name,
			)

		results.append(
			CheckEntry(
				name=check.name,
				outcome=outcome,
				message=message,
				optional=check.optional,
			)
		)

	return OracleReport(results=tuple(results))


def build_oracle_report(
	*,
	logger: logging.Logger,
	requirements: Callable[[], Sequence[BaseCheck]],
	executor: RuntimeCheckExecutor,
) -> OracleReport:
	"""Lists and evaluates the checks of an oracle phase.

	If building the check list fails, the report holds a single failed entry named <requirements>,
	so callers always get a report.

	Args:
		logger: Receives requirement and check failures.
		requirements: Callable that builds the phase checks.
		executor: Phase executor passed to those checks.

	Returns:
		The finished oracle report.
	"""
	try:
		checks = requirements()
	except Exception as exc:
		message = f"failed to enumerate requirements: {type(exc).__name__}: {exc}"
		logger.error(message)

		# Report a setup failure as a failed entry, like a check failure.
		return OracleReport(
			results=(
				CheckEntry(
					name="<requirements>",
					outcome=CheckOutcome.FAILED,
					message=message,
					optional=False,
				),
			)
		)

	return run_checks(checks, logger=logger, executor=executor)


def log_oracle_report(
	logger: logging.Logger,
	*,
	label: str,
	report: OracleReport,
	verbose: bool = False,
) -> bool:
	"""Logs an oracle report, with a log level that fits each outcome.

	Passing checks are left out by default to keep the output short. Warnings and failures are
	always logged.

	Args:
		logger: Receives the messages.
		label: Phase label put in each message.
		report: Report to log.
		verbose: Whether to log passing checks.

	Returns:
		True when all required checks passed.
	"""
	for result in report.results:
		if result.outcome == CheckOutcome.PASSED:
			if verbose:
				logger.info(
					"[%s] %s: PASSED: %s",
					label,
					result.name,
					result.message,
				)
		elif result.outcome == CheckOutcome.WARNING:
			logger.warning(
				"[%s] %s: WARNING: %s",
				label,
				result.name,
				result.message,
			)
		else:
			logger.error(
				"[%s] %s: FAILED: %s",
				label,
				result.name,
				result.message,
			)

	return report.ok
