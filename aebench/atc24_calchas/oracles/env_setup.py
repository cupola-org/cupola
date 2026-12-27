from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase, PathKind
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import (
	ToolFinder,
	python_probe,
	tool_command_check,
	tool_version_check,
)

_PYTHON_MIN_VERSION = (3, 6, 0)
_REQUIRED_PY_MODULES = ("numpy", "pandas", "sklearn", "matplotlib")


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Verify the documented interpreter and Python dependencies."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the interpreter, the README, requirements.txt and the imports.

		The pinned requirements need an old Python, so agents install them into a venv, for example
		/tmp/venv38 from uv venv --python 3.8. The checks use the first python3 of at least 3.6 in
		which all the dependencies import, on PATH or in a venv, as tool_lookup describes.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(_REQUIRED_PY_MODULES, min_version=_PYTHON_MIN_VERSION[:2]),
		)
		checks: list[BaseCheck] = [
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=_PYTHON_MIN_VERSION,
			),
			self.path_check(
				name="readme_exists",
				path=self.runtime_path("README.md"),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="requirements_exists",
				path=self.runtime_path("requirements.txt"),
				kind=PathKind.FILE,
			),
		]
		for module in _REQUIRED_PY_MODULES:
			checks.append(
				tool_command_check(
					name=f"dep_{module}_importable",
					finder=python,
					cmd=("python3", "-B", "-c", f"import {module}"),
					timeout_seconds=120.0,
				)
			)
		return tuple(checks)
