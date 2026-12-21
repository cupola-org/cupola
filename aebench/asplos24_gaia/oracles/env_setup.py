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
	PYTHON_MIN_VERSION,
	README_PATH,
	REQUIRED_PY_MODULES,
)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Confirm the environment is ready.

	It needs a usable python3, the fetched repo with its dependency manifest, and the third-party
	dependencies installed and importable. The interpreter is the first python3 of at least
	PYTHON_MIN_VERSION in which all the dependencies import, on PATH or in a venv the agent created,
	as tool_lookup describes.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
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
				timeout_seconds=120.0,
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
					cwd=self.runtime_path(),
					timeout_seconds=120.0,
				)
			)

		return tuple(checks)
