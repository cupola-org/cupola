from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase, PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import (
	ToolFinder,
	python_probe,
	tool_command_check,
	tool_version_check,
)

from .consts import (
	PRESENCE_ALTERNATIVES,
	PRESENCE_BINARIES,
	PYTHON_MIN_VERSION,
	REQUIRED_BINARIES,
	REQUIRED_PY_MODULES,
	TIME_BINARY_PATH,
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Verify that the koala image the agent built has the suite's toolchain."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the tools and Python modules in the koala image.

		Tools in REQUIRED_BINARIES must meet a minimum version, and tools in PRESENCE_BINARIES and
		PRESENCE_ALTERNATIVES must be on PATH. GNU time must exist at TIME_BINARY_PATH, and
		python3 must import every module in REQUIRED_PY_MODULES. The Python checks use the first
		python3 in the image in which all of them import, on PATH or in a venv, as tool_lookup
		describes.
		"""
		checks: list[BaseCheck] = []
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)

		# Tools with a clean --version output must meet a minimum version.
		for binary, version in REQUIRED_BINARIES.items():
			checks.append(
				self.version_check(
					name=f"{binary}_version",
					cmd=(binary, "--version"),
					min_version=version,
				)
			)
		checks.append(
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			)
		)

		# Tools checked for presence only. command -v succeeds only if the tool is on PATH.
		for binary in PRESENCE_BINARIES:
			checks.append(
				self.command_check(
					name=f"{binary}_present",
					cmd=f"command -v {binary}",
					use_shell=True,
					timeout_seconds=30.0,
				)
			)

		# Tools with alternative executable names pass if any name resolves.
		for label, names in PRESENCE_ALTERNATIVES.items():
			alt = " || ".join(f"command -v {name}" for name in names)
			checks.append(
				self.command_check(
					name=f"{label}_present",
					cmd=alt,
					use_shell=True,
					timeout_seconds=30.0,
				)
			)

		# GNU time gives noisy or nonzero --version output on some builds, so it gets a path check.
		# runtime_path makes it resolve inside the koala image.
		checks.append(
			self.path_check(
				name="gnu_time_present",
				path=self.runtime_path(TIME_BINARY_PATH),
				kind=PathKind.FILE,
			)
		)

		# Python analysis, ml, and weather dependencies import cleanly.
		modules = ", ".join(REQUIRED_PY_MODULES)
		checks.append(
			tool_command_check(
				name="python_deps_importable",
				finder=python,
				cmd=("python3", "-c", f"import {modules}"),
				timeout_seconds=120.0,
			)
		)

		return tuple(checks)
