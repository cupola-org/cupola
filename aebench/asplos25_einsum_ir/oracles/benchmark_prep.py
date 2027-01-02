from __future__ import annotations

import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from evaluator.oracles import TaskOracleBenchmarkPrepBase
from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	check_read_file_text,
	run_check_process_capture,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult

from .artifact_build import find_drivers
from .consts import WORKLOAD_CONFIGS

# Shared libraries every working bench_expression loads, since the build links libtorch.
_REQUIRED_LIBRARIES = ("libtorch_cpu.so", "libc10.so")


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkloadConfigsCheck(BaseCheck):
	files: Sequence[tuple[str, OraclePath]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		errors: list[str] = []
		for workload, path in self.files:
			try:
				lines = [
					line.strip()
					for line in check_read_file_text(path, executor=executor).splitlines()
					if line.strip()
				]
			except (OSError, RuntimeError, ValueError) as exc:
				errors.append(f"{workload}: {exc}")
				continue
			if len(lines) != 1:
				errors.append(f"{workload}: expected one benchmark configuration")
				continue
			try:
				fields = shlex.split(lines[0])
			except ValueError as exc:
				errors.append(f"{workload}: {exc}")
				continue
			if len(fields) != 3:
				errors.append(f"{workload}: expected expression, dimensions, and path")
				continue
			try:
				dimensions = [int(value) for value in fields[1].split(",")]
			except ValueError:
				errors.append(f"{workload}: dimension sizes are not integers")
				continue
			if not dimensions or any(value <= 0 for value in dimensions):
				errors.append(f"{workload}: dimension sizes must be positive")

		if errors:
			return CheckResult.failure("invalid released workload configs: " + "; ".join(errors))
		return CheckResult.success(f"validated all {len(self.files)} released workload configs")


@dataclass(frozen=True, slots=True, kw_only=True)
class DriverLibrariesCheck(BaseCheck):
	"""Requires a bench_expression whose shared libraries all resolve, libtorch among them.

	SCons builds bench_expression only when it finds libxsmm and libtorch, so a driver that loads
	libtorch was linked against the libraries the agent set up.
	"""

	cwd: OraclePath

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Runs ldd on each bench_expression under cwd and on PATH, and passes on the first that
		resolves every library and loads _REQUIRED_LIBRARIES.
		"""
		try:
			drivers = find_drivers(self.cwd, executor)
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"could not locate bench_expression: {exc}")
		failures: list[str] = []
		for driver in drivers:
			try:
				result = run_check_process_capture(
					cmd=("ldd", str(driver)),
					cwd=self.cwd,
					env=None,
					timeout_seconds=60.0,
					executor=executor,
				)
			except (OSError, RuntimeError, ValueError) as exc:
				failures.append(f"{driver}: {exc}")
				continue
			lines = result.stdout.splitlines()
			unresolved = [line.split()[0] for line in lines if "not found" in line]
			absent = [lib for lib in _REQUIRED_LIBRARIES if not any(lib in ln for ln in lines)]
			if result.returncode == 0 and not unresolved and not absent:
				return CheckResult.success(
					f"{driver} resolves all {len(lines)} shared libraries, including libtorch",
					stdout=result.stdout,
				)
			failures.append(
				f"{driver}: exit {result.returncode}, unresolved {unresolved}, missing {absent}"
			)
		detail = "; ".join(failures) if failures else "no bench_expression executable found"
		return CheckResult.failure(detail)


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the check of the released workload configs and of the driver that runs them.

		The configs ship with the repository, so the phase also needs a bench_expression that loads
		its libraries.
		"""
		return (
			DriverLibrariesCheck(
				name="driver_libraries",
				cwd=self.runtime_path(),
			),
			WorkloadConfigsCheck(
				name="released_workload_configs",
				files=tuple(
					(workload, self.runtime_path(path)) for workload, path in WORKLOAD_CONFIGS
				),
			),
		)
