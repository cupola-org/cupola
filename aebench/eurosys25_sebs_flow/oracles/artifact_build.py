from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_command_check

from .consts import PYTHON_MIN_VERSION, REQUIRED_PY_MODULES

_ANALYSIS_SCRIPTS = (
	"analysis/cold_starts.py",
	"analysis/overhead.py",
	"analysis/overhead_storage.py",
	"analysis/invo_lat.py",
)


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns the check that the scoped analysis scripts compile.

		It uses the python3 that env_setup picks, the first one in which the analysis modules
		import.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)
		return (
			tool_command_check(
				name="scoped_analysis_scripts_compile",
				finder=python,
				cmd=(
					"python3",
					"-B",
					"-c",
					"import sys; [compile(open(path, 'rb').read(), path, 'exec') for path in sys.argv[1:]]",
					*_ANALYSIS_SCRIPTS,
				),
				cwd=self.runtime_path(),
				timeout_seconds=120.0,
			),
		)
