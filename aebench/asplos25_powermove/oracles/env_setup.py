from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check, tool_version_check

from .interpreter import EXPERIMENT_MODULES, experiment_python


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the interpreter and the third-party imports of the test scripts.

		The README names no dependencies, so the checks use the first python3 of at least 3.8 in
		which all of them import, on PATH or in a venv, as tool_lookup describes.
		"""
		python = experiment_python(self.runtime_path())
		return (
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=(3, 8, 0),
			),
			*(
				tool_command_check(
					name=f"{module}_importable",
					finder=python,
					cmd=("python3", "-B", "-c", f"import {module}; print({module}.__version__)"),
					timeout_seconds=120.0,
				)
				for module in EXPERIMENT_MODULES
			),
		)
