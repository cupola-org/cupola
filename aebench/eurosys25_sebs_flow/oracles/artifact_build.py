from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_command_check

from .consts import ANALYSIS_DIR, ANALYSIS_SCRIPTS, PYTHON_MIN_VERSION, REQUIRED_PY_MODULES


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	def requirements(self) -> Sequence[BaseCheck]:
		"""Returns one check per scoped analysis script that it loads and prints its usage.

		The scripts are plain Python with nothing to compile, so loading them is their build. Each
		script imports its modules and parses its arguments at the top, so --help loads every
		module the script uses and exits before it reads data. The checks run in analysis/, as
		analysis/README.md does, with the python3 that env_setup picks, the first one in which
		the analysis modules import.
		"""
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)
		return tuple(
			tool_command_check(
				name=f"{script.removesuffix('.py')}_loads",
				finder=python,
				cmd=("python3", "-B", script, "--help"),
				cwd=self.runtime_path(ANALYSIS_DIR),
				timeout_seconds=120.0,
				signature="usage:",
			)
			for script in ANALYSIS_SCRIPTS
		)
