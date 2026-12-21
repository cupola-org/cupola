from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check

from .interpreter import experiment_python

# PowerMove is pure Python with no build step, so the build is that both compilers and the QASM
# parser the test scripts use import from the repository root.
_IMPORTS = "import mvqc, enola, qiskit.qasm2; print('OK mvqc enola qiskit.qasm2 import')"


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		return (
			tool_command_check(
				name="powermove_import",
				finder=experiment_python(self.runtime_path()),
				cmd=("python3", "-B", "-c", _IMPORTS),
				cwd=self.runtime_path(),
				timeout_seconds=120.0,
				signature="OK mvqc enola qiskit.qasm2 import",
			),
		)
