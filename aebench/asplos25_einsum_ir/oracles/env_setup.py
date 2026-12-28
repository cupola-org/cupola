from __future__ import annotations

import fnmatch
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.oracle_checks_runtime import (
	OraclePath,
	RuntimeCheckExecutor,
	run_check_process_capture,
)
from evaluator.oracles.reporting import BaseCheck, CheckResult
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_version_check

# The libraries the README has the agent build or install, by name, as file name globs. libtorch
# ships in the torch wheel.
DEPENDENCY_LIBRARIES = {
	"libxsmm": ("libxsmm.a", "libxsmm.so*"),
	"OpenBLAS": ("libopenblas.a", "libopenblas.so*"),
	"libtorch": ("libtorch_cpu.so", "libtorch.so"),
}
# Where the libraries can be, the workspace first. The agent image has none of them.
SEARCH_ROOTS = (".", "/home", "/root", "/usr", "/opt")


@dataclass(frozen=True, slots=True, kw_only=True)
class DependencyLibrariesCheck(BaseCheck):
	"""Requires a file of each library in libraries under one of roots.

	Attributes:
		cwd: The directory relative roots start from.
		roots: The directories to search, each without crossing into other file systems.
		libraries: File name globs of each library, by the library's name.
	"""

	cwd: OraclePath
	roots: Sequence[str]
	libraries: Mapping[str, Sequence[str]]

	def check(self, executor: RuntimeCheckExecutor) -> CheckResult:
		"""Runs one find over roots and checks that every library has a match.

		Directories that cannot be read are skipped, so find's exit code is not checked.
		"""
		expression: list[str] = []
		for globs in self.libraries.values():
			for pattern in globs:
				expression += [*(["-o"] if expression else []), "-name", pattern]
		try:
			result = run_check_process_capture(
				cmd=("find", *self.roots, "-xdev", "(", *expression, ")", "-print"),
				cwd=self.cwd,
				env=None,
				timeout_seconds=300.0,
				capture_limit_chars=1_000_000,
				executor=executor,
			)
		except (OSError, RuntimeError, ValueError) as exc:
			return CheckResult.failure(f"could not search for the libraries: {exc}")
		if result.timed_out:
			return CheckResult.failure("the search for the libraries timed out")
		found: dict[str, str] = {}
		for line in result.stdout.splitlines():
			name = PurePosixPath(line).name
			for library, globs in self.libraries.items():
				if library not in found and any(fnmatch.fnmatch(name, g) for g in globs):
					found[library] = line
		missing = [library for library in self.libraries if library not in found]
		if missing:
			return CheckResult.failure(
				f"not found under {', '.join(self.roots)}: {', '.join(missing)}"
			)
		return CheckResult.success(
			"found " + ", ".join(f"{library} at {path}" for library, path in found.items())
		)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the Python and C++ compiler version checks and the dependency library check.

		The agent image already has Python and a C++ compiler, so the phase also needs the libxsmm,
		OpenBLAS and libtorch libraries the agent builds or installs.
		"""
		return (
			# The first python3 of at least 3.8, on PATH or in a venv, as tool_lookup describes.
			tool_version_check(
				name="python3_version",
				finder=ToolFinder(
					"python3",
					workspace=self.runtime_path(),
					probe=python_probe((), min_version=(3, 8)),
				),
				args=("--version",),
				min_version=(3, 8, 0),
			),
			self.version_check(
				name="cxx_compiler",
				cmd=("c++", "--version"),
				min_version=(7, 0, 0),
			),
			DependencyLibrariesCheck(
				name="dependency_libraries",
				cwd=self.runtime_path(),
				roots=SEARCH_ROOTS,
				libraries=DEPENDENCY_LIBRARIES,
			),
		)
