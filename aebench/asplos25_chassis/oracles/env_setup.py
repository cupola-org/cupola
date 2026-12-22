from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, tool_command_check, tool_version_check

from .common import PYTHON_MIN_VERSION, PYTHON_MODULES, python_finder, racket_finder

# The program that ASPLOS25.md's clang -lvdt test compiles and links against libvdt.
_VDT_PROGRAM = "#include <vdt/vdtMath.h>\nint main() { return 0; }\n"


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Check the toolchains and libraries that ASPLOS25.md installs."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the version checks, the Python imports and a link against libvdt.

		rustup, juliaup and the Racket installer put their tools outside the default PATH, and cmake
		can come from pip, so every tool but make is found through the tool lookup, and the link
		against libvdt runs with the clang it finds first on PATH.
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
		clang = ToolFinder("clang", workspace=workspace)
		for tool, finder, version in (
			("clang", clang, (14, 0, 0)),
			("cmake", ToolFinder("cmake", workspace=workspace), (3, 0, 0)),
		):
			checks.append(
				tool_version_check(
					name=tool, finder=finder, args=("--version",), min_version=version
				)
			)
		checks.append(
			self.version_check(name="make", cmd=("make", "--version"), min_version=(3, 81, 0))
		)
		checks += [
			tool_command_check(
				name="python_evaluation_libraries",
				finder=python,
				cmd=("python3", "-B", "-c", f"import {', '.join(PYTHON_MODULES)}"),
				timeout_seconds=120.0,
			),
			tool_command_check(
				name="vdt_library",
				finder=clang,
				cmd=("clang++", "-x", "c++", "-", "-lvdt", "-o", "/dev/null"),
				stdin_text=_VDT_PROGRAM,
				timeout_seconds=60.0,
			),
		]
		return tuple(checks)
