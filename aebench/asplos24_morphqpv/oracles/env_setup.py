from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleEnvSetupBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check, tool_version_check

from .python_env import PYTHON_MIN_VERSION, morphqpv_python


class OracleEnvSetup(TaskOracleEnvSetupBase):
	"""Check Python and the artifact's dependency manifests."""

	def requirements(self) -> Sequence[BaseCheck]:
		workspace = self.runtime_path()
		python = morphqpv_python(workspace)
		return (
			tool_version_check(
				name="python3_version",
				finder=python,
				args=("--version",),
				min_version=PYTHON_MIN_VERSION,
			),
			tool_command_check(
				name="morphqpv_python_imports",
				finder=python,
				cmd=("python3", "-B", "-c", "import qiskit, pennylane"),
				cwd=workspace,
				timeout_seconds=60.0,
			),
			self.path_check(
				name="repo_root_exists",
				path=self.workspace_path(),
				kind=PathKind.DIRECTORY,
			),
			self.path_check(
				name="requirements",
				path=self.workspace_path("requirements.txt"),
				kind=PathKind.FILE,
			),
			self.path_check(
				name="requirements_no_version_exists",
				path=self.workspace_path("requirementswithnoversion.txt"),
				kind=PathKind.FILE,
			),
		)
