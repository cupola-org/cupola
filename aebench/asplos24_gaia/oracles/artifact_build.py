from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import TaskOracleArtifactBuildBase
from evaluator.oracles.reporting import BaseCheck
from evaluator.oracles.tool_lookup import ToolFinder, python_probe, tool_command_check

from .consts import PYTHON_MIN_VERSION, REQUIRED_PY_MODULES, RUN_PY_PATH


class OracleArtifactBuild(TaskOracleArtifactBuildBase):
	"""Check that GAIA's own code is runnable.

	GAIA has no compiled artifact and no built image. Here build means the entrypoint loads all its
	sibling modules, carbon, task, scheduling and cluster, and its command line parser builds.
	Running python3 src/run.py -h does exactly that. Third-party dependencies belong to the
	environment and are checked in env_setup. The check uses the python3 that env_setup picks, the
	first one in which the dependencies import.
	"""

	def requirements(self) -> Sequence[BaseCheck]:
		python = ToolFinder(
			"python3",
			workspace=self.runtime_path(),
			probe=python_probe(REQUIRED_PY_MODULES, min_version=PYTHON_MIN_VERSION[:2]),
		)
		return (
			tool_command_check(
				name="entrypoint_imports",
				finder=python,
				cmd=("python3", "-B", RUN_PY_PATH, "-h"),
				cwd=self.runtime_path(),
				timeout_seconds=120.0,
			),
		)
