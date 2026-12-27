from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import tool_command_check

from .interpreter import experiment_python
from .parsing import PythonSourcesCheck

_ENTRYPOINTS = (
	"Experiments/Diff_model.py",
	"Experiments/Prediction_performance.py",
)
# What the two entrypoints import beyond the standard library.
_ENTRYPOINT_IMPORTS = "import numpy, pandas, sklearn.ensemble, sklearn.svm"
_IMPORT_TIMEOUT_SECONDS = 120.0


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Compile both pure-Python experiment entrypoints and import what they use."""

	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns a check that the entrypoints compile and one that their imports load.

		The entrypoints ship in the checkout, so only the imports, in the python3 that
		interpreter.py finds, need the environment the agent installed.
		"""
		return (
			PythonSourcesCheck(
				name="experiment_entrypoints_compile",
				root=self.runtime_path(),
				paths=_ENTRYPOINTS,
			),
			tool_command_check(
				name="experiment_imports_load",
				finder=experiment_python(self.runtime_path()),
				cmd=("python3", "-B", "-c", _ENTRYPOINT_IMPORTS),
				timeout_seconds=_IMPORT_TIMEOUT_SECONDS,
			),
		)
