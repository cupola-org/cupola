from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles.bases import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check, tool_version_check

from .python_env import REQUIRED_MODULES, morphqpv_python


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Check the expected Qiskit and PennyLane versions and required imports."""

	def requirements(self) -> Sequence[BaseCheck]:
		workspace = self.runtime_path()
		python = morphqpv_python(workspace)
		return (
			tool_version_check(
				name="qiskit_version",
				finder=python,
				args=("-B", "-c", "import qiskit; print(qiskit.__version__)"),
				min_version=(0, 25, 1),
				max_version=(0, 25, 99),
			),
			tool_version_check(
				name="pennylane_version",
				finder=python,
				args=("-B", "-c", "import pennylane; print(pennylane.__version__)"),
				min_version=(0, 32, 0),
				max_version=(0, 32, 99),
			),
			tool_command_check(
				name="packages_importable",
				finder=python,
				cmd=("python3", "-B", "-c", f"import {', '.join(REQUIRED_MODULES)}"),
				cwd=workspace,
				timeout_seconds=60.0,
			),
			# The plugin is used by the noisy qiskit.aer path. The task's local simulations
			# can run with PennyLane's own simulator.
			tool_command_check(
				name="pennylane_qiskit_importable",
				finder=python,
				cmd=("python3", "-B", "-c", "import pennylane_qiskit"),
				cwd=workspace,
				timeout_seconds=60.0,
				optional=True,
			),
		)
