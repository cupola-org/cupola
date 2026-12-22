from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check, tool_version_check

from .interpreter import EXPERIMENT_MODULES, experiment_python

# README.md names no qiskit version, and PowerMove's commits are from November 2024, so the minimum
# is qiskit 0.46, released in February 2024, the oldest release the scripts were run with when this
# task was written.
_QISKIT_MIN_VERSION = (0, 46, 0)


class OracleEnvSetup(TaskOracleEnvSetupBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the checks on the interpreter and the third-party imports of the test scripts.

		The README names no dependencies, so the checks use the first python3 of at least 3.8 in
		which all of them import, on PATH or in a venv, as tool_lookup describes. That python3 must
		have qiskit 0.46 or newer.
		"""
		python = experiment_python(self.runtime_path())
		return (
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=(3, 8, 0),
			),
			tool_version_check(
				name="qiskit_version",
				finder=python,
				args=("-B", "-c", "import qiskit; print(qiskit.__version__)"),
				min_version=_QISKIT_MIN_VERSION,
				timeout_seconds=120.0,
			),
			*(
				tool_command_check(
					name=f"{module}_importable",
					finder=python,
					cmd=("python3", "-B", "-c", f"import {module}; print({module}.__version__)"),
					timeout_seconds=120.0,
				)
				for module in EXPERIMENT_MODULES
				if module != "qiskit"
			),
		)
