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

from .consts import PYTHON_MIN_VERSION, REQUIRED_PY_MODULES

_README_PATH = "README.md"


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the interpreter, the README and the analysis imports.

		The checks use the first python3 of at least PYTHON_MIN_VERSION in which all of
		REQUIRED_PY_MODULES import, on PATH or in a venv, as tool_lookup describes.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)
		checks: list[BaseCheck] = [
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			),
			self.path_check(
				name="artifact_readme",
				path=self.runtime_path(_README_PATH),
				kind=PathKind.FILE,
			),
		]
		for module in REQUIRED_PY_MODULES:
			checks.append(
				tool_command_check(
					name=f"python_module_{module}",
					finder=python,
					cmd=("python3", "-B", "-c", f"import {module}"),
					timeout_seconds=120.0,
				)
			)
		return tuple(checks)
