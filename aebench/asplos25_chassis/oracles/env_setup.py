from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check, tool_version_check

from .common import PYTHON_MIN_VERSION, PYTHON_MODULES, python_finder, racket_finder

# Compiles and links a program against libvdt, as ASPLOS25.md's clang -lvdt test does.
_VDT_SCRIPT = (
	"printf '#include <vdt/vdtMath.h>\\nint main() { return 0; }\\n' "
	"| clang++ -x c++ - -lvdt -o /dev/null"
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Check the toolchains and libraries that ASPLOS25.md installs."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the version checks, the Python imports and a link against libvdt.

		rustup, juliaup and the Racket installer put their tools outside the default PATH, so racket,
		rustc, julia and the venv's python3 are found through the tool lookup.
		"""
		workspace = self.runtime_path()
		python = python_finder(workspace)
		checks: list[BaseCheck] = [
			tool_version_check(
				name="racket",
				finder=racket_finder(workspace),
				args=("--version",),
				min_version=(8, 0, 0),
			),
			tool_version_check(
				name="rustc",
				finder=ToolFinder("rustc", workspace=workspace),
				args=("--version",),
				min_version=(1, 77, 2),
			),
			tool_version_check(
				name="python3",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			),
			tool_version_check(
				name="julia",
				finder=ToolFinder("julia", workspace=workspace),
				args=("--version",),
				min_version=(1, 10, 0),
			),
		]
		for tool, version in (("clang", (14, 0, 0)), ("cmake", (3, 0, 0)), ("make", (3, 81, 0))):
			checks.append(
				self.version_check(name=tool, cmd=(tool, "--version"), min_version=version)
			)
		checks += [
			tool_command_check(
				name="python_evaluation_libraries",
				finder=python,
				cmd=("python3", "-B", "-c", f"import {', '.join(PYTHON_MODULES)}"),
				timeout_seconds=120.0,
			),
			self.command_check(
				name="vdt_library",
				cmd=("sh", "-c", _VDT_SCRIPT),
				timeout_seconds=60.0,
			),
		]
		return tuple(checks)
