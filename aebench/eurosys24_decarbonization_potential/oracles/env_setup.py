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

from .consts import (
	PYTHON_MAX_MINOR_VERSION,
	PYTHON_MIN_VERSION,
	README_PATH,
	REQUIRED_PY_MODULES,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the interpreter, the README and the third-party imports.

		The README tells the user to install the dependencies into a .venv, so the checks use the
		first python3 between 3.8 and 3.11 in which all of them import, on PATH or in a venv, as
		tool_lookup describes.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(
				REQUIRED_PY_MODULES,
				min_version=PYTHON_MIN_VERSION[:2],
				max_version=PYTHON_MAX_MINOR_VERSION,
			),
		)
		checks: list[BaseCheck] = [
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			),
			self.path_check(
				name="readme_exists",
				path=self.runtime_path(README_PATH),
				kind=PathKind.FILE,
			),
		]
		for module in REQUIRED_PY_MODULES:
			checks.append(
				tool_command_check(
					name=f"dep_{module}_importable",
					finder=python,
					cmd=("python3", "-B", "-c", f"import {module}"),
					timeout_seconds=120.0,
				)
			)
		return tuple(checks)
